/* A small QR code encoder for the call-forwarding step (a dial code for the phone's camera). No dependencies, nothing loaded.
   Byte mode, error correction M, versions 1 to 3 (up to 42 bytes: every dial code fits), best of the eight masks by the
   standard penalty rules. window.QR.matrix(text) -> {size, mask, version, rows: [[0|1]]} or null when the text is too long;
   window.QR.svg(text, {scale, margin, label}) -> an <svg> string ('' when too long). Checked against a reference encoder by
   tools/qr_test.mjs. */
(function (root) {
  const SPEC = { 1: { data: 16, ec: 10, align: [] }, 2: { data: 28, ec: 16, align: [6, 18] }, 3: { data: 44, ec: 26, align: [6, 22] } };
  // GF(256), polynomial 0x11d
  const EXP = new Array(512), LOG = new Array(256);
  for (let i = 0, x = 1; i < 255; i++) { EXP[i] = x; LOG[x] = i; x <<= 1; if (x & 256) x ^= 0x11d; }
  for (let i = 255; i < 512; i++) EXP[i] = EXP[i - 255];
  const mul = (a, b) => (a && b ? EXP[LOG[a] + LOG[b]] : 0);
  function ecBytes(data, n) {
    let gen = [1];
    for (let i = 0; i < n; i++) { const next = new Array(gen.length + 1).fill(0); gen.forEach((g, j) => { next[j] ^= g; next[j + 1] ^= mul(g, EXP[i]); }); gen = next; }
    const rem = new Array(n).fill(0);
    data.forEach(d => { const f = d ^ rem.shift(); rem.push(0); for (let j = 0; j < n; j++) rem[j] ^= mul(gen[j + 1], f); });
    return rem;
  }
  function utf8(text) {
    const out = [];
    for (const ch of unescape(encodeURIComponent(String(text)))) out.push(ch.charCodeAt(0));
    return out;
  }
  function codewords(bytes, version) {
    const cap = SPEC[version].data, bits = [];
    const push = (v, n) => { for (let i = n - 1; i >= 0; i--) bits.push((v >> i) & 1); };
    push(4, 4); push(bytes.length, 8); bytes.forEach(b => push(b, 8));
    push(0, Math.min(4, cap * 8 - bits.length));
    while (bits.length % 8) bits.push(0);
    const data = [];
    for (let i = 0; i < bits.length; i += 8) data.push(parseInt(bits.slice(i, i + 8).join(''), 2));
    for (let pad = 0; data.length < cap; pad++) data.push(pad % 2 ? 0x11 : 0xec);
    return data.concat(ecBytes(data, SPEC[version].ec));
  }
  const MASKS = [(r, c) => (r + c) % 2 === 0, r => r % 2 === 0, (r, c) => c % 3 === 0, (r, c) => (r + c) % 3 === 0,
    (r, c) => (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0, (r, c) => ((r * c) % 2) + ((r * c) % 3) === 0,
    (r, c) => (((r * c) % 2) + ((r * c) % 3)) % 2 === 0, (r, c) => (((r + c) % 2) + ((r * c) % 3)) % 2 === 0];
  function formatBits(mask) {   // error correction M = 00
    const d = mask; let rem = d;
    for (let i = 0; i < 10; i++) rem = (rem << 1) ^ ((rem >> 9) * 0x537);
    return ((d << 10) | rem) ^ 0x5412;
  }
  function build(words, version, mask) {
    const n = 17 + 4 * version, m = [], fn = [];
    for (let i = 0; i < n; i++) { m.push(new Array(n).fill(0)); fn.push(new Array(n).fill(false)); }
    const set = (r, c, v) => { m[r][c] = v ? 1 : 0; fn[r][c] = true; };
    const finder = (r0, c0) => { for (let r = -1; r <= 7; r++) for (let c = -1; c <= 7; c++) { const rr = r0 + r, cc = c0 + c; if (rr < 0 || cc < 0 || rr >= n || cc >= n) continue;
      set(rr, cc, r >= 0 && r <= 6 && c >= 0 && c <= 6 && (r === 0 || r === 6 || c === 0 || c === 6 || (r >= 2 && r <= 4 && c >= 2 && c <= 4))); } };
    finder(0, 0); finder(0, n - 7); finder(n - 7, 0);
    for (let i = 8; i < n - 8; i++) { set(6, i, i % 2 === 0); set(i, 6, i % 2 === 0); }
    const al = SPEC[version].align;
    al.forEach(r => al.forEach(c => { if (fn[r][c]) return; for (let dr = -2; dr <= 2; dr++) for (let dc = -2; dc <= 2; dc++) set(r + dr, c + dc, Math.max(Math.abs(dr), Math.abs(dc)) !== 1); }));
    // format information (reserved first, written last)
    const fmt = formatBits(mask);
    for (let i = 0; i < 15; i++) {
      const v = (fmt >> i) & 1;
      set(i < 6 ? i : i < 8 ? i + 1 : n - 15 + i, 8, v);          // down column 8
      set(8, i < 8 ? n - i - 1 : i < 9 ? 15 - i : 14 - i, v);     // along row 8
    }
    set(n - 8, 8, 1);   // the dark module
    // data, zigzag from the bottom right
    let k = 0; const total = words.length * 8;
    for (let right = n - 1; right >= 1; right -= 2) {
      if (right === 6) right = 5;
      for (let v = 0; v < n; v++) for (let j = 0; j < 2; j++) {
        const c = right - j, up = ((right + 1) & 2) === 0, r = up ? n - 1 - v : v;
        if (fn[r][c]) continue;
        let b = k < total ? (words[k >> 3] >> (7 - (k & 7))) & 1 : 0; k++;
        if (MASKS[mask](r, c)) b ^= 1;
        m[r][c] = b;
      }
    }
    return m;
  }
  function penalty(m) {
    const n = m.length; let p = 0, dark = 0;
    const line = get => { for (let a = 0; a < n; a++) { let run = 1; for (let b = 1; b < n; b++) { if (get(a, b) === get(a, b - 1)) { run++; if (run === 5) p += 3; else if (run > 5) p++; } else run = 1; }
      for (let b = 0; b + 10 < n; b++) { const s = []; for (let i = 0; i < 11; i++) s.push(get(a, b + i)); const t = s.join(''); if (t === '10111010000' || t === '00001011101') p += 40; } } };
    line((a, b) => m[a][b]); line((a, b) => m[b][a]);
    for (let r = 0; r < n - 1; r++) for (let c = 0; c < n - 1; c++) if (m[r][c] === m[r][c + 1] && m[r][c] === m[r + 1][c] && m[r][c] === m[r + 1][c + 1]) p += 3;
    m.forEach(row => row.forEach(v => { dark += v; }));
    return p + Math.floor(Math.abs(dark * 20 - n * n * 10) / (n * n)) * 10;
  }
  function matrix(text, forceMask) {
    const bytes = utf8(text);
    const version = [1, 2, 3].find(v => bytes.length <= SPEC[v].data - 2);
    if (!version) return null;
    const words = codewords(bytes, version);
    let best = null;
    for (let mask = 0; mask < 8; mask++) {
      if (forceMask != null && mask !== forceMask) continue;
      const rows = build(words, version, mask), score = penalty(rows);
      if (!best || score < best.score) best = { rows, mask, score };
    }
    return { size: best.rows.length, mask: best.mask, version, rows: best.rows };
  }
  function svg(text, opts) {
    const o = opts || {}, q = matrix(text); if (!q) return '';
    const margin = o.margin == null ? 4 : o.margin, n = q.size + margin * 2, scale = o.scale || 5;
    let path = '';
    q.rows.forEach((row, r) => row.forEach((v, c) => { if (v) path += 'M' + (c + margin) + ' ' + (r + margin) + 'h1v1h-1z'; }));
    const label = String(o.label || 'QR code').replace(/[&<>"]/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[ch]));
    return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ' + n + ' ' + n + '" width="' + n * scale + '" height="' + n * scale + '" role="img" aria-label="' + label + '" shape-rendering="crispEdges">' +
      '<rect width="' + n + '" height="' + n + '" fill="#fff"/><path d="' + path + '" fill="#000"/></svg>';
  }
  root.QR = { matrix, svg };
})(typeof window !== 'undefined' ? window : globalThis);
