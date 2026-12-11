import { createSource, FIXTURES } from './source.js';
import { esc, isObj, dig, classifyNumber, splitFrames, normAddr } from './format.js';

const $ = id => document.getElementById(id);
const source = createSource();
const S = { snap: null, err: null, tab: 'overview', fixture: 'demo' };
const TABS = [['overview', 'Overview'], ['power', 'INA / Power'], ['payload', 'Payload'], ['i2c', 'I²C e Unknown'], ['diag', 'Servizi e diagnostica'], ['json', 'Raw JSON']];

// ---------- small renderers (every raw string is escaped: it is untrusted text)
const absent = t => `<span class="absent">${t}</span>`;
const pre = t => (t === undefined ? absent('non presente') : t === '' ? absent('vuoto') : `<pre>${esc(t)}</pre>`);
const show = v => (v === undefined ? absent('non presente') : v === null ? absent('null') : typeof v === 'string' ? esc(v) : esc(JSON.stringify(v)));
const status = v => (v === undefined ? absent('non presente') : `<span class="status">${esc(v)}</span>`);
const tri = v => v === true ? 'risponde alla scansione' : v === false ? 'non risponde alla scansione' : v === null ? 'non determinato (null)' : absent('non presente');
function num(v, rawStr) {
  if (v === undefined) return absent('non presente');
  if (v === null) return absent('null');
  if (typeof v !== 'number') return esc(v);
  const c = classifyNumber(v, nearAbs());
  const txt = esc(rawStr ?? String(v));
  return c === 'zero' ? `<span class="zero mono">${txt}<span class="tag">= 0</span></span>`
    : c === 'near' ? `<span class="near mono">${txt}<span class="tag">≈ 0</span></span>` : `<span class="mono">${txt}</span>`;
}
const nearAbs = () => { const x = parseFloat($('near').value); return Number.isFinite(x) && x >= 0 ? x : 0; };
const sshState = s => s.ssh_ok === true ? 'SSH riuscito' : s.ssh_ok === false ? 'SSH FALLITO' : 'stato SSH non indicato';
const notAcquired = s => s.ssh_ok === false;
const table = (cap, head, rows) => `<div class="tablewrap"><table><caption>${cap}</caption><thead><tr>${head.map(h => `<th scope="col">${h}</th>`).join('')}</tr></thead><tbody>${rows.join('') || `<tr><td colspan="${head.length}">${absent('nessuna riga nello snapshot')}</td></tr>`}</tbody></table></div>`;
const kv = pairs => `<dl class="kv">${pairs.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('')}</dl>`;

// ---------- views
const V = {};
V.overview = s => {
  const c = s.components ?? {}, a = s.adapters ?? {};
  const buses = c.i2c?.buses, ser = c.serial?.devices, run = c.services?.running;
  const na = notAcquired(s) ? absent('non acquisito (SSH fallito)') : null;
  const when = s.captured_at ?? s.timestamp ?? s._fixture?.captured_at;
  return (notAcquired(s) ? `<div class="banner" role="alert"><strong>Connessione SSH fallita.</strong> Le liste vuote qui sotto non significano “nessun dispositivo”: i dati non sono stati acquisiti.<br>Dettaglio: ${show(s.error ?? s.ssh_error ?? s.raw?.ssh?.stderr)}</div>` : '') +
    `<h2>Connessione</h2>` + kv([['Target', show(s.target)], ['Esito SSH', esc(sshState(s))], ['Schema', show(s.schema)], ['Ultimo aggiornamento noto', when ? esc(when) : absent('non fornito dallo snapshot')]]) +
    `<h2>Acquisizione</h2>` + kv([
      ['Servizi (righe raw)', na ?? (Array.isArray(run) ? `${run.length} righe, stato ${status(c.services?.status)}` : absent('non presente'))],
      ['Bus I²C', na ?? (Array.isArray(buses) ? buses.map(b => `bus ${esc(b.bus)} (${esc(b.device ?? '?')}): scan_status ${status(b.scan_status)}, ${Array.isArray(b.addresses) ? b.addresses.length + ' indirizzi osservati' : 'indirizzi non presenti'}`).join('<br>') || absent('nessun bus nello snapshot') : absent('non presente'))],
      ['Dispositivi seriali', na ?? (Array.isArray(ser) ? (ser.length ? ser.map(d => `<code>${esc(d)}</code>`).join(' ') : absent('lista vuota ricevuta')) : absent('non presente'))],
      ['Adapter', Object.keys(a).length ? Object.entries(a).map(([k, v]) => `${esc(k)} <span class="mono">${esc(v?.adapter ?? '')}</span>: ${status(v?.status)}`).join('<br>') : absent('nessun adapter nello snapshot')],
    ]);
};

V.power = s => {
  const p = s.adapters?.power;
  if (!p) return `<h2>INA / Power</h2><p>${absent('adapter power non presente nello snapshot')}</p>`;
  const cv = isObj(p.readings) ? Object.entries(p.readings) : [];
  const rs = p.raw_snapshot, rr = Array.isArray(rs?.readings) ? rs.readings : [];
  const scan = ch => (b, a) => { const bus = s.components?.i2c?.buses?.find(x => x.bus === b); return Array.isArray(bus?.addresses) ? (bus.addresses.map(normAddr).includes(normAddr(a)) ? 'sì' : 'no') : absent('—'); };
  return `<h2>INA / Power</h2>
  <p class="note">Due fonti distinte, con precisione diversa: <code>config -v</code> mostra correnti arrotondate a mA interi; lo snapshot di <code>ina219.py</code> riporta stringhe a tre decimali. Un valore zero è un valore, non un esito.</p>
  <p>Adapter <code>${esc(p.adapter ?? '?')}</code>: ${status(p.status)}</p>` +
    table('config -v (adapter cubesatsim.config-v)', ['Canale', 'Tensione V', 'Corrente mA (interi)', 'Stato lettura'], cv.map(([ch, r]) => `<tr><th scope="row">${esc(ch)}</th><td>${num(r?.voltage_v)}</td><td>${num(r?.current_ma)}</td><td>${status(r?.status)}</td></tr>`)) +
    `<h3>Output originale di config -v</h3>${pre(p.raw_output)}${p.raw_error ? `<h3>Errore</h3>${pre(p.raw_error)}` : ''}` +
    `<h2>raw_snapshot (ina219.py)</h2>${rs ? `<p>Adapter <code>${esc(rs.adapter ?? '?')}</code>: ${status(rs.status)}</p>` : ''}` +
    table('Letture dello snapshot', ['Canale', 'Ruolo', 'Bus', 'Indirizzo', 'bus_voltage_v', 'current_ma', 'raw tensione', 'raw corrente', 'i2c_address_responded', 'Indirizzo nella scansione del bus'],
      rr.map(r => `<tr><th scope="row">${esc(r.channel)}</th><td>${show(r.role)}</td><td>${show(r.bus)}</td><td class="mono">${show(r.address)}</td><td>${num(r.bus_voltage_v, r.raw?.bus_voltage_v)}</td><td>${num(r.current_ma, r.raw?.current_ma)}</td><td class="mono">${show(r.raw?.bus_voltage_v)}</td><td class="mono">${show(r.raw?.current_ma)}</td><td>${tri(r.i2c_address_responded)}</td><td>${scan()(r.bus, r.address)}</td></tr>`)) +
    (rs ? `<h3>Output originale di ina219.py</h3>${pre(rs.raw_output)}${rs.raw_error ? `<h3>Errore</h3>${pre(rs.raw_error)}` : ''}` : '');
};

V.payload = s => {
  const p = s.adapters?.payload;
  if (!p) return `<h2>Payload</h2><p>${absent('adapter payload non presente nello snapshot')}</p>`;
  const { frames, outside } = splitFrames(p.raw_output);
  return `<h2>Payload (flusso seriale della Pico)</h2>
  <p class="note">Adapter <code>${esc(p.adapter ?? '?')}</code>: ${status(p.status)}. I frame sono mostrati esattamente come ricevuti, delimitati da <code>_START_FLAG_</code> e <code>_END_FLAG_</code>. Nessun parser BME280/MPU6050 è attivo in questo prototipo.</p>` +
    `<h3>Frame delimitati: ${frames.length}</h3>` + (frames.length ? frames.map((f, i) => `<p class="mono">Frame ${i + 1}</p>${pre(f)}`).join('') : `<p>${absent('nessun frame completo nell’output')}</p>`) +
    (outside.trim() ? `<h3>Testo fuori dai marcatori</h3>${pre(outside)}` : '') +
    `<details><summary>Output seriale completo</summary>${pre(p.raw_output)}</details>${p.raw_error ? `<h3>Errore</h3>${pre(p.raw_error)}` : ''}`;
};

V.i2c = s => {
  const buses = s.components?.i2c?.buses;
  if (notAcquired(s) && !Array.isArray(buses)) return `<h2>I²C e Unknown</h2><p>${absent('non acquisito (SSH fallito)')}</p>`;
  return `<h2>I²C e Unknown</h2><p class="note">Sono indirizzi <strong>osservati</strong> da una scansione, non dispositivi identificati: nessun modello viene attribuito. La lunghezza dell’elenco è quella ricevuta dal backend.</p>` +
    (Array.isArray(buses) ? buses.map(b => `<h3>Bus ${esc(b.bus)} (${esc(b.device ?? '?')}): scan_status ${status(b.scan_status)}</h3>` +
      (Array.isArray(b.addresses) ? `<p>${b.addresses.length} indirizzi osservati${b.addresses.length > 20 ? ' (elenco molto lungo: va letto come ricevuto, non come numero di sensori)' : ''}</p><div class="chips mono">${b.addresses.map(a => `<span>${esc(a)}</span>`).join('') || absent('nessun indirizzo')}</div>` : `<p>${absent('addresses non presente')}</p>`) +
      `<details><summary>raw_scan</summary>${pre(b.raw_scan)}</details>${b.raw_error ? `<h3>raw_error</h3>${pre(b.raw_error)}` : ''}`).join('') : `<p>${absent('components.i2c.buses non presente')}</p>`);
};

V.diag = s => {
  const run = s.components?.services?.running, raw = s.raw;
  return `<h2>Servizi</h2><p>Stato elenco: ${status(s.components?.services?.status)}</p>` +
    (Array.isArray(run) ? (run.length ? pre(run.join('\n')) : `<p>${absent(notAcquired(s) ? 'non acquisito (SSH fallito)' : 'lista vuota ricevuta')}</p>`) : `<p>${absent('non presente')}</p>`) +
    `<h2>Comandi eseguiti sulla Zero</h2>` + (isObj(raw) && Object.keys(raw).length ? Object.entries(raw).map(([k, r]) =>
      `<details><summary>${esc(k)} (returncode ${show(r?.returncode)})</summary>${kv([['Comando', `<code>${esc(r?.command ?? '')}</code>`]])}<h3>stdout</h3>${pre(r?.stdout)}<h3>stderr</h3>${pre(r?.stderr)}</details>`).join('') : `<p>${absent('raw non presente nello snapshot')}</p>`);
};

V.json = s => `<h2>Raw JSON</h2><p class="note">Snapshot completo, inclusi i campi sconosciuti.</p><p><button id="copy" type="button">Copia</button> <button id="dl" type="button">Scarica .json</button> <span id="copied" role="status"></span></p><pre>${esc(JSON.stringify(s, null, 2))}</pre>`;

// ---------- shell
function render() {
  const live = source.kind === 'live';
  $('badge').className = 'badge' + (live ? ' live' : '');
  $('badge').textContent = live ? 'LIVE (endpoint proposto)' : 'DEMO / FIXTURE: dati NON live';
  $('srcline').textContent = live ? `sorgente: ${source.url}` : `sorgente: fixtures/${S.fixture}.json`;
  $('fixwrap').hidden = live;
  $('tabs').innerHTML = TABS.map(([id, l]) => `<button role="tab" id="t-${id}" aria-selected="${id === S.tab}" aria-controls="view" tabindex="${id === S.tab ? 0 : -1}" data-tab="${id}">${l}</button>`).join('');
  $('view').setAttribute('aria-labelledby', 't-' + S.tab);
  $('view').innerHTML = S.err ? `<div class="banner" role="alert"><strong>Caricamento snapshot fallito.</strong><br>${esc(S.err)}</div>` : S.snap ? V[S.tab](S.snap) : '…';
  if (S.tab === 'json' && S.snap) {
    $('copy').onclick = async () => { try { await navigator.clipboard.writeText(JSON.stringify(S.snap, null, 2)); $('copied').textContent = 'Copiato.'; } catch (e) { $('copied').textContent = 'Copia non riuscita: ' + e.message; } };
    $('dl').onclick = () => { const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([JSON.stringify(S.snap, null, 2)], { type: 'application/json' })); a.download = 'snapshot.json'; a.click(); };
  }
}
async function load() {
  try { S.snap = await source.load(S.fixture); S.err = null; } catch (e) { S.snap = null; S.err = String(e.message ?? e); }
  render();
}
$('tabs').addEventListener('click', e => { const t = e.target.closest('[data-tab]'); if (t) { S.tab = t.dataset.tab; location.hash = S.tab; render(); } });
$('tabs').addEventListener('keydown', e => {
  const i = TABS.findIndex(t => t[0] === S.tab), d = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
  if (d) { S.tab = TABS[(i + d + TABS.length) % TABS.length][0]; render(); $('t-' + S.tab).focus(); }
});
$('fixture').innerHTML = FIXTURES.map(([k, l]) => `<option value="${k}">${esc(l)}</option>`).join('');
$('fixture').onchange = e => { S.fixture = e.target.value; load(); };
$('near').oninput = render;
$('reload').onclick = load;
if (TABS.some(t => t[0] === location.hash.slice(1))) S.tab = location.hash.slice(1);
load();
