// site/start/assets/qr.js against reference matrices (tools/fixtures/qr_reference.json): every module of every mask must match,
// the chosen mask must be one of the eight, a text that is too long gives null / '' (the page then shows no QR code).
//   node tools/qr_test.mjs      exit 0 = pass
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
require('../site/start/assets/qr.js');
const QR = globalThis.QR;
const ref = JSON.parse(readFileSync(new URL('./fixtures/qr_reference.json', import.meta.url), 'utf8')).cases;
let failed = 0, n = 0;
const bad = m => { failed++; console.log('FAIL ' + m); };
for (const [key, want] of Object.entries(ref)) {
  const cut = key.lastIndexOf('|'), text = key.slice(0, cut), mask = +key.slice(cut + 1);
  const q = QR.matrix(text, mask); n++;
  if (!q || q.version !== want.v || q.rows.map(r => r.join('')).join('\n') !== want.rows.join('\n')) bad(`${text} mask ${mask}: modules differ from the reference`);
}
const q = QR.matrix('tel:*717135550142');
if (!(q && q.mask >= 0 && q.mask < 8 && q.size === 25)) bad('automatic mask / size');
if (QR.matrix('x'.repeat(43)) !== null || QR.svg('x'.repeat(43)) !== '') bad('a text over 42 bytes must give no code');
const svg = QR.svg('tel:*717135550142', { label: 'Code <1>' });
if (!(svg.startsWith('<svg') && svg.includes('aria-label="Code &lt;1&gt;"') && svg.includes('viewBox="0 0 33 33"'))) bad('svg output');
console.log(`qr_test: ${n} reference matrices, ${failed} problem(s)`);
process.exit(failed ? 1 : 0);
