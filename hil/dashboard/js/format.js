// Pure helpers (no DOM). Presentation only: nothing here judges a measurement.
export const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
export const isObj = v => v !== null && typeof v === 'object' && !Array.isArray(v);
export function dig(o, path) {
  let c = o;
  for (const k of path.split('.')) { if (!isObj(c) || !(k in c)) return undefined; c = c[k]; }
  return c;
}
// 'zero' = exactly 0, 'near' = 0 < |v| <= nearAbs, 'value' = anything else, 'n/a' = not a finite number
export function classifyNumber(v, nearAbs) {
  if (typeof v !== 'number' || !Number.isFinite(v)) return 'n/a';
  if (v === 0) return 'zero';
  return Math.abs(v) <= nearAbs ? 'near' : 'value';
}
// Splits serial text on _START_FLAG_ ... _END_FLAG_. Frame text is kept exactly as received.
export function splitFrames(raw) {
  if (typeof raw !== 'string') return { frames: [], outside: '' };
  const re = /_START_FLAG_([\s\S]*?)_END_FLAG_/g;
  const frames = [];
  let m;
  while ((m = re.exec(raw))) frames.push(m[1]);
  return { frames, outside: raw.replace(re, '') };
}
export const normAddr = a => (typeof a === 'string' ? a.toLowerCase() : a);
