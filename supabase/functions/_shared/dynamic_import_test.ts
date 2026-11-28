// Static guard (live test 2026-11-28): the hosted Supabase bundle only carries npm packages it can see statically, so a dynamic
// import whose specifier is a variable ("const spec = 'npm:…'; await import(spec)") deploys fine and then fails at the first call
// with "Could not find constraint '<pkg>' in the list of packages". Every dynamic import in a function (non-test file) must
// therefore name its specifier as a plain string literal, and no "npm:" specifier may be kept in a variable for later.
import { liveModel } from "./claude.ts";
import { assert, eq } from "./test_util.ts";

const ROOT = new URL("../", import.meta.url);   // supabase/functions/

function* sources(dir: URL): Generator<URL> {
  for (const e of Deno.readDirSync(dir)) {
    if (e.name.startsWith(".") || e.name === "node_modules") continue;
    const u = new URL(e.name + (e.isDirectory ? "/" : ""), dir);
    if (e.isDirectory) yield* sources(u);
    else if (/\.(ts|tsx|js|mjs)$/.test(e.name) && !/_test\.(ts|tsx|js|mjs)$/.test(e.name)) yield u;
  }
}

/** Drops // and /* *\/ comments (good enough for this repo's code: no "//" inside the string literals that matter here). */
const stripComments = (src: string) => src.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:"'`\\])\/\/.*$/gm, "$1");

/** Problems in one source text: dynamic imports with a non-literal specifier, and "npm:" specifiers outside an import. */
export function dynamicImportProblems(src: string): string[] {
  const code = stripComments(src), out: string[] = [];
  for (const m of code.matchAll(/\bimport\s*\(\s*([^)]*?)\s*\)/g)) {
    const arg = m[1];
    const literal = /^"[^"]*"$/.test(arg) || /^'[^']*'$/.test(arg) || /^`[^`$]*`$/.test(arg);
    if (!literal) out.push(`non-literal import(${arg})`);
  }
  for (const m of code.matchAll(/["'`](npm:[^"'`]+)["'`]/g)) {
    const before = code.slice(Math.max(0, m.index! - 40), m.index!);
    if (!/(\bimport\s*\(\s*|\bfrom\s+|\bimport\s+)$/.test(before)) out.push(`"${m[1]}" kept outside an import`);
  }
  return out;
}

Deno.test("guard self-test: flags a variable specifier and a stored npm: spec, passes literal imports", () => {
  eq(dynamicImportProblems(`const spec = SDK; const { default: A } = await import(spec);`), ["non-literal import(spec)"]);
  eq(dynamicImportProblems(`const SDK_SPEC = "npm:@anthropic-ai/sdk@0.130.0";`), [`"npm:@anthropic-ai/sdk@0.130.0" kept outside an import`]);
  eq(dynamicImportProblems("await import(`npm:x@${v}`)").length, 1, "template with a substitution is not literal");
  eq(dynamicImportProblems(`const m = await import("npm:@anthropic-ai/sdk@0.130.0");`), []);
  eq(dynamicImportProblems(`const load = () => import('npm:a@1');\nimport { x } from "npm:b@2";`), []);
  eq(dynamicImportProblems(`// await import(spec)\n/* import(spec) */ const a = 1;`), [], "comments are ignored");
});

Deno.test("no non-literal dynamic import (or stored npm: specifier) in supabase/functions (non-test files)", () => {
  const bad: string[] = [];
  let n = 0;
  for (const u of sources(ROOT)) {
    n++;
    for (const p of dynamicImportProblems(Deno.readTextFileSync(u))) bad.push(`${u.pathname.replace(ROOT.pathname, "")}: ${p}`);
  }
  assert(n > 20, `scanned ${n} files (expected the whole functions tree)`);
  eq(bad, [], "use a literal specifier: await import(\"npm:pkg@x.y.z\")");
});

Deno.test("quote model: a failed SDK load surfaces as claude_sdk_load_failed with the loader's message (logged by errorReply)", async () => {
  const m = liveModel(() => Promise.reject(new Error("Could not find constraint '@anthropic-ai/sdk@0.130.0' in the list of packages")));
  try {
    await m.complete({ system: "s", user: "u", schema: {}, promptHash: "h" });
    throw new Error("expected a rejection");
  } catch (e) {
    const msg = (e as Error).message;
    assert(msg.startsWith("claude_sdk_load_failed: Could not find constraint"), msg);
  }
});
