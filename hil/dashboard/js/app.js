import { createSource, FIXTURES, MODES } from './source.js';
import { esc, isObj, dig, classifyNumber, splitFrames, normAddr } from './format.js';

const $ = id => document.getElementById(id);
const source = createSource();
const S = {
  snap: null,
  err: null,
  tab: 'overview',
  fixture: 'demo',
  rfEvents: [],
  rfStatus: { status: 'not_connected' },
  logging: { active: false, events: 0, rows: 0 },
  cameraImageUrl: null,
  cameraImageStatus: 'Nessuna immagine caricata.',
  cameraImageLoading: false,
  cameraImageLabel: 'Immagine ricevuta',
};
let stopRf = null;
let sshPollTimer = null;
let sshLoadInFlight = false;
const TABS = [['overview', 'Overview'], ['power', 'INA / Power'], ['payload', 'Pico / UART'], ['i2c', 'I²C e Unknown'], ['diag', 'Servizi e diagnostica'], ['json', 'Raw JSON']];
const SSH_TABS = [...TABS, ['camera', 'Immagine SSDV']];
const RF_TABS = [['overview', 'Overview'], ['rf', 'Ricezione RF'], ['json', 'Raw JSON']];
const visibleTabs = () => source.kind === 'rf' ? RF_TABS : source.kind === 'ssh' ? SSH_TABS : TABS;

async function loggingRequest(path, body) {
  const response = await fetch(`/api/hil/v1/log/${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body ?? {}),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error ?? `logging API: HTTP ${response.status}`);
  return result;
}

function renderLoggingControls() {
  const active = S.logging.active === true;
  const compatible = S.logging.source_mode === source.mode;
  $('log-start').disabled = source.kind === 'fixture' || active;
  $('log-stop').hidden = !active;
  $('log-status').className = active ? 'recording' : '';
  if (S.logging.error) {
    $('log-status').textContent = `Logging error: ${S.logging.error}`;
  } else if (active) {
    const sourceText = compatible
      ? `${S.logging.source_backend}: ${S.logging.events} events / ${S.logging.rows} fields`
      : `active for ${S.logging.source_mode}; current mode is not being logged`;
    $('log-status').textContent = `${sourceText}; ${S.logging.path}`;
  } else if (source.kind === 'fixture') {
    $('log-status').textContent = 'Select SSH or RF to log live data';
  } else {
    $('log-status').textContent = 'Logging off';
  }
}

function renderFoxDBProfileControls() {
  $('foxdb-profile-controls').hidden = !(
    source.kind === 'rf' && S.rfStatus.receiver === 'FoxTelem FOXDB'
  );
}

async function appendLogRecord(eventType, record) {
  if (!S.logging.active || S.logging.source_mode !== source.mode) return;
  try {
    S.logging = await loggingRequest('append', {
      source_mode: source.mode,
      event_type: eventType,
      record,
    });
    S.logging.error = null;
  } catch (error) {
    if (S.logging.active && S.logging.source_mode === source.mode) {
      S.logging.error = error.message;
    }
  }
  renderLoggingControls();
}

function updateLoggingPoll() {
  if (sshPollTimer !== null) {
    clearInterval(sshPollTimer);
    sshPollTimer = null;
  }
  if (source.kind === 'ssh' && S.logging.active && S.logging.source_mode === 'ssh') {
    sshPollTimer = setInterval(() => { void load(); }, 5000);
  }
}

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
    : c === 'near' ? `<span class="near mono">${txt}<span class="tag">vicino a 0</span></span>` : `<span class="mono">${txt}</span>`;
}
const nearAbs = () => { const x = parseFloat($('near').value); return Number.isFinite(x) && x >= 0 ? x : 0; };
const sshState = s => s.transport === 'local'
  ? s.collector_ok === false ? 'raccolta locale FALLITA' : 'raccolta locale riuscita'
  : s.ssh_ok === true ? 'SSH riuscito' : s.ssh_ok === false ? 'SSH FALLITO' : 'stato SSH non indicato';
const notAcquired = s => s.transport === 'local' ? s.collector_ok === false : s.ssh_ok === false;
const acquisitionFailure = s => s.transport === 'local'
  ? 'non acquisito (raccolta locale fallita)'
  : 'non acquisito (SSH fallito)';
const table = (cap, head, rows) => `<div class="tablewrap"><table><caption>${cap}</caption><thead><tr>${head.map(h => `<th scope="col">${h}</th>`).join('')}</tr></thead><tbody>${rows.join('') || `<tr><td colspan="${head.length}">${absent('nessuna riga nello snapshot')}</td></tr>`}</tbody></table></div>`;
const kv = pairs => `<dl class="kv">${pairs.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('')}</dl>`;

// ---------- views
const V = {};
V.overview = s => {
  const c = s.components ?? {}, a = s.adapters ?? {};
  const buses = c.i2c?.buses, ser = c.serial?.devices, run = c.services?.running;
  const na = notAcquired(s) ? absent(acquisitionFailure(s)) : null;
  const when = s.captured_at ?? s.timestamp ?? s._fixture?.captured_at;
  return (notAcquired(s) ? `<div class="banner" role="alert"><strong>Acquisizione fallita.</strong> Le liste vuote qui sotto non significano "nessun dispositivo": i dati non sono stati acquisiti.<br>Dettaglio: ${show(s.error ?? s.ssh_error ?? s.raw?.ssh?.stderr)}</div>` : '') +
    `<h2>Connessione</h2>` + kv([['Target', show(s.target)], ['Trasporto', show(s.transport ?? 'ssh')], ['Esito acquisizione', esc(sshState(s))], ['Schema', show(s.schema)], ['Ultimo aggiornamento noto', when ? esc(when) : absent('non fornito dallo snapshot')]]) +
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
  if (p.status === 'not_collected') return `<h2>INA / Power</h2><p class="note">Non acquisita in SSH ONLY. Seleziona RF ONLY per vedere i valori effettivamente trasmessi; saranno mostrati solo i campi presenti nel formato radio attivo.</p>`;
  const cv = isObj(p.readings) ? Object.entries(p.readings) : [];
  const rs = p.raw_snapshot, rr = Array.isArray(rs?.readings) ? rs.readings : [];
  const runtimeSnapshot = rs?.adapter === 'cubesatsim.runtime-power';
  const activeScan = s.components?.i2c?.buses?.some(x => x.scan_status === 'ok');
  const configTable = p.adapter === 'cubesatsim.config-v' || cv.length
    ? table('config -v (adapter cubesatsim.config-v)', ['Canale', 'Tensione V', 'Corrente mA (interi)', 'Stato lettura'], cv.map(([ch, r]) => `<tr><th scope="row">${esc(ch)}</th><td>${num(r?.voltage_v)}</td><td>${num(r?.current_ma)}</td><td>${status(r?.status)}</td></tr>`))
    : `<p class="note">config -v non eseguito: i valori seguenti provengono dal campionamento già effettuato dal runtime.</p>`;
  const scan = (b, a) => {
    const bus = s.components?.i2c?.buses?.find(x => x.bus === b);
    if (bus?.scan_status !== 'ok') return absent('scansione non eseguita');
    return Array.isArray(bus.addresses) ? (bus.addresses.map(normAddr).includes(normAddr(a)) ? 'sì' : 'no') : absent('non disponibile');
  };
  const measurementText = runtimeSnapshot ? 'valore serializzato nel runtime' : 'raw';
  return `<h2>INA / Power</h2>
  <p class="note">${runtimeSnapshot ? 'Valori letti dal runtime CubeSatSim e pubblicati passivamente; nessuna seconda lettura I²C viene avviata dal backend. Le stringhe a tre decimali rappresentano i valori runtime dopo il parsing, non i registri grezzi INA.' : 'Due fonti distinte, con precisione diversa: <code>config -v</code> mostra correnti arrotondate a mA interi; lo snapshot di <code>ina219.py</code> riporta stringhe a tre decimali.'} Un valore zero è un valore, non un esito.</p>
  <p>Adapter <code>${esc(p.adapter ?? '?')}</code>: ${status(p.status)}</p>` +
    configTable +
    (p.adapter === 'cubesatsim.config-v' ? `<h3>Output originale di config -v</h3>${pre(p.raw_output)}${p.raw_error ? `<h3>Errore</h3>${pre(p.raw_error)}` : ''}` : '') +
    `<h2>${runtimeSnapshot ? 'Snapshot del runtime' : 'raw_snapshot (ina219.py)'}</h2>${rs ? `<p>Adapter <code>${esc(rs.adapter ?? '?')}</code>: ${status(rs.status)}${rs.source ? `; sorgente: ${esc(rs.source)}` : ''}${rs.failure_mode !== undefined ? `; failure_mode: ${show(rs.failure_mode)}` : ''}${rs.captured_at ? `; timestamp: ${esc(rs.captured_at)}` : ''}</p>` : ''}` +
    table(runtimeSnapshot ? 'Letture già campionate dal runtime' : 'Letture dello snapshot', ['Canale', 'Ruolo', 'Bus', 'Indirizzo', 'bus_voltage_v', 'current_ma', `${measurementText} tensione`, `${measurementText} corrente`, 'i2c_address_responded', activeScan ? 'Indirizzo nella scansione del bus' : 'Confronto con scansione'],
      rr.map(r => `<tr><th scope="row">${esc(r.channel)}</th><td>${show(r.role)}</td><td>${show(r.bus)}</td><td class="mono">${show(r.address)}</td><td>${num(r.bus_voltage_v, r.raw?.bus_voltage_v)}</td><td>${num(r.current_ma, r.raw?.current_ma)}</td><td class="mono">${show(r.raw?.bus_voltage_v)}</td><td class="mono">${show(r.raw?.current_ma)}</td><td>${tri(r.i2c_address_responded)}</td><td>${scan(r.bus, r.address)}</td></tr>`)) +
    (rs ? `<h3>Output originale</h3>${pre(rs.raw_output)}${rs.raw_error ? `<h3>Errore</h3>${pre(rs.raw_error)}` : ''}` : '');
};

V.payload = s => {
  const p = s.adapters?.payload;
  if (!p) return `<h2>Pico / UART</h2><p>${absent('adapter payload non presente nello snapshot')}</p>`;
  const { frames, outside } = splitFrames(p.raw_output);
  return `<h2>Pico / UART (log del runtime)</h2>
  <p class="note">Adapter <code>${esc(p.adapter ?? '?')}</code>: ${status(p.status)}. I frame provengono dal log passivo del runtime, non da una lettura concorrente della UART; sono mostrati delimitati da <code>_START_FLAG_</code> e <code>_END_FLAG_</code>. Nessun parser BME280/MPU6050 è attivo in questo prototipo.</p>` +
    `<h3>Frame delimitati: ${frames.length}</h3>` + (frames.length ? frames.map((f, i) => `<p class="mono">Frame ${i + 1}</p>${pre(f)}`).join('') : `<p>${absent("nessun frame completo nell'output")}</p>`) +
    (outside.trim() ? `<h3>Testo fuori dai marcatori</h3>${pre(outside)}` : '') +
    `<details><summary>Output seriale completo</summary>${pre(p.raw_output)}</details>${p.raw_error ? `<h3>Errore</h3>${pre(p.raw_error)}` : ''}`;
};

V.i2c = s => {
  const buses = s.components?.i2c?.buses;
  if (notAcquired(s) && !Array.isArray(buses)) return `<h2>I²C e Unknown</h2><p>${absent(acquisitionFailure(s))}</p>`;
  const activeScan = Array.isArray(buses) && buses.some(b => b.scan_status === 'ok');
  return `<h2>I²C e Unknown</h2><p class="note">${activeScan ? 'Gli indirizzi sono <strong>osservati</strong> da una scansione, non dispositivi identificati: nessun modello viene attribuito.' : 'Nessuna scansione I²C attiva è stata eseguita da questa API. Gli eventuali indirizzi sono client registrati in sysfs, non una lista completa dei dispositivi sul bus.'} La lunghezza dell'elenco è quella ricevuta dal backend.</p>` +
    (Array.isArray(buses) ? buses.map(b => `<h3>Bus ${esc(b.bus)} (${esc(b.device ?? '?')}): scan_status ${status(b.scan_status)}</h3>` +
      (Array.isArray(b.addresses) ? `<p>${b.addresses.length} indirizzi osservati${b.addresses.length > 20 ? ' (elenco molto lungo: va letto come ricevuto, non come numero di sensori)' : ''}</p><div class="chips mono">${b.addresses.map(a => `<span>${esc(a)}</span>`).join('') || absent('nessun indirizzo')}</div>` : `<p>${absent('addresses non presente')}</p>`) +
      `<details><summary>raw_scan</summary>${pre(b.raw_scan)}</details>${b.raw_error ? `<h3>raw_error</h3>${pre(b.raw_error)}` : ''}`).join('') : `<p>${absent('components.i2c.buses non presente')}</p>`);
};

V.diag = s => {
  const run = s.components?.services?.running, raw = s.raw;
  return `<h2>Servizi</h2><p>Stato elenco: ${status(s.components?.services?.status)}</p>` +
    (Array.isArray(run) ? (run.length ? pre(run.join('\n')) : `<p>${absent(notAcquired(s) ? acquisitionFailure(s) : 'lista vuota ricevuta')}</p>`) : `<p>${absent('non presente')}</p>`) +
    `<h2>Comandi eseguiti sulla Zero</h2>` + (isObj(raw) && Object.keys(raw).length ? Object.entries(raw).map(([k, r]) =>
      `<details><summary>${esc(k)} (returncode ${show(r?.returncode)})</summary>${kv([['Comando', `<code>${esc(r?.command ?? '')}</code>`]])}<h3>stdout</h3>${pre(r?.stdout)}<h3>stderr</h3>${pre(r?.stderr)}</details>`).join('') : `<p>${absent('raw non presente nello snapshot')}</p>`);
};

V.json = s => `<h2>Raw JSON</h2><p class="note">Snapshot completo, inclusi i campi sconosciuti.</p><p><button id="copy" type="button">Copia</button> <button id="dl" type="button">Scarica .json</button> <span id="copied" role="status"></span></p><pre>${esc(JSON.stringify(s, null, 2))}</pre>`;

const rfTelemetry = telemetry => {
  if (!telemetry || telemetry.status === 'not_found') return absent('nessun marker BAT CubeSatSim riconosciuto');
  if (telemetry.status !== 'decoded') return status('marker BAT presente, valori batteria non validi');
  const tokens = telemetry.payload_tokens ?? [];
  const flags = Array.isArray(telemetry.flags) && telemetry.flags.length
    ? telemetry.flags.map(esc).join(', ')
    : absent('nessun flag rilevato');
  return `<details><summary>${esc(telemetry.battery_voltage_raw)} V / ${esc(telemetry.battery_current_raw)} mA</summary>` +
    `${kv([['Flag', flags], ['Payload sensori', `${tokens.length} token, non interpretati`]])}` +
    `<h4>Token payload (ordine ricevuto)</h4>${pre(tokens.map((token, index) => `${index}: ${token}`).join('\n'))}</details>`;
};

const foxdbFields = packet => {
  const rows = (packet.fields ?? []).map(field =>
    `<tr><td>${show(field.index)}</td><th scope="row">${esc(field.field ?? '')}${field.short_name ? ` <small>(${esc(field.short_name)})</small>` : ''}</th><td class="mono">${show(field.raw_value)}</td><td>${field.converted_value === undefined ? absent('non convertito') : `${show(field.converted_value)} ${show(field.unit)}`}</td></tr>`
  );
  return `<details><summary>${esc(packet.value_format ?? 'raw_unconverted')}: ${rows.length} fields</summary>` +
    table('FOXDB fields (raw value preserved; profile conversion when available)', ['Index', 'FoxTelem profile field', 'Raw value', 'Converted value / unit'], rows) +
    `<p>Profile layout: ${show(packet.layout_profile)}</p></details>`;
};

const foxdbType = packet => packet.telemetry_type_name
  ? `${show(packet.telemetry_type)} (${esc(packet.telemetry_type_name)})`
  : show(packet.telemetry_type);

V.rf = state => {
  const foxdb = state.rfStatus.receiver === 'FoxTelem FOXDB';
  const rfError = state.rfStatus.error ??
    (state.rfStatus.row_errors ? state.rfStatus.row_errors.join('; ') : null);
  const rows = [...state.rfEvents].reverse().map(packet => foxdb
    ? `<tr><td>${show(packet.report_date)}</td><td>${show(packet.fox_id)}</td><td>${show(packet.reset_count)}</td><td>${show(packet.uptime)}</td><td>${foxdbType(packet)}</td><td>${show(packet.mode)}</td><td>${foxdbFields(packet)}</td></tr>`
    : `<tr><td class="mono">${esc(packet.received_at)}</td><td>${show(packet.destination)}</td><td>${show(packet.source)}</td><td>${status(packet.decode_status)}</td><td>${rfTelemetry(packet.telemetry)}</td><td>${show(packet.information_text)}</td><td><details><summary>AX.25 raw</summary><code>${esc(packet.frame_hex)}</code><br>Information hex: <code>${esc(packet.information_hex)}</code></details></td></tr>`
  );
  return `<h2>RF ONLY: ${foxdb ? 'FoxTelem FOXDB' : 'Direwolf / AFSK'}</h2>
    <p>Stato ricevitore: ${status(state.rfStatus.status)}${rfError ? `<br>Dettaglio: ${show(rfError)}` : ''}</p>
    <p>${state.rfEvents.length} record ricevuti da quando questa pagina è stata aperta. Nessuna valutazione automatica dell'esito radio.</p>` +
    (foxdb
      ? `<p class="note">Sorgente locale in sola lettura. I valori raw salvati da FoxTelem restano sempre visibili; etichette, unità e conversioni sono mostrate quando il profilo importato corrisponde al tipo e al numero di campi. Conversioni non supportate restano raw.</p>` +
        table('Record FoxTelem FOXDB', ['Data report', 'Fox ID', 'Reset', 'Uptime', 'Tipo', 'Mode', 'Campi'], rows)
      : table('Frame AX.25 ricevuti', ['Ora', 'Destinazione', 'Sorgente', 'Decodifica header', 'Telemetria CubeSatSim', 'Informazione', 'Frame grezzo'], rows));
};

V.rfOverview = state => {
  const packet = state.rfEvents[state.rfEvents.length - 1];
  if (!packet) {
    return `<h2>Overview: telemetria RF</h2><p>${absent('in attesa del primo record RF')}</p>`;
  }
  if (packet.transport === 'foxtelem-foxdb') {
    const latest = {};
    for (const event of state.rfEvents) {
      if (event.transport === 'foxtelem-foxdb' && ['RT', 'MIN', 'MAX'].includes(event.telemetry_type_name)) {
        latest[event.telemetry_type_name] = event;
      }
    }
    const records = ['RT', 'MIN', 'MAX'].map(type => latest[type]).filter(Boolean);
    if (records.length) {
      const byIndex = type => new Map(
        (latest[type]?.fields ?? []).map(field => [field.index, field]),
      );
      const fieldsByType = {
        RT: byIndex('RT'),
        MIN: byIndex('MIN'),
        MAX: byIndex('MAX'),
      };
      const indexes = [...new Set(records.flatMap(event => event.fields.map(field => field.index)))].sort((a, b) => a - b);
      const valueCell = field => {
        if (!field) return absent('non ricevuto');
        if (field.converted_value === undefined) {
          return `<span class="mono">${show(field.raw_value)}</span> <small>(raw)</small>`;
        }
        const value = Number(field.converted_value);
        const display = Number.isFinite(value)
          ? num(value, String(field.converted_value))
          : show(field.converted_value);
        return `${display}<br><small>raw: ${show(field.raw_value)}</small>`;
      };
      const rows = indexes.map(index => {
        const field = fieldsByType.RT.get(index)
          ?? fieldsByType.MIN.get(index)
          ?? fieldsByType.MAX.get(index);
        const label = esc(field?.field ?? `field_${index}`);
        const shortName = field?.short_name
          ? ` <small>(${esc(field.short_name)})</small>`
          : '';
        const unit = field?.unit ? esc(field.unit) : 'non disponibile';
        return `<tr><th scope="row">${label}${shortName}</th><td>${valueCell(fieldsByType.RT.get(index))}</td><td>${valueCell(fieldsByType.MIN.get(index))}</td><td>${valueCell(fieldsByType.MAX.get(index))}</td><td>${unit}</td></tr>`;
      });
      const latestRecord = records.reduce((a, b) => (
        (b.report_date ?? '') > (a.report_date ?? '') ? b : a
      ));
      return `<h2>Overview: FoxTelem RT, MIN e MAX</h2>` +
      `${kv([
        ['Report più recente', show(latestRecord.report_date)],
        ['Reset', show(latestRecord.reset_count)],
        ['Uptime RT', show(latest.RT?.uptime)],
      ])}` +
      `<p class="note">RT è la lettura corrente; MIN e MAX sono gli estremi registrati dal reset. Le conversioni usano i profili FoxTelem corrispondenti. Il valore raw resta visibile sotto ogni conversione; colori e margine funzionano come nelle viste SSH.</p>` +
      table('Valori telemetrici', ['Campo', 'RT corrente', 'MIN dal reset', 'MAX dal reset', 'Unità'], rows);
    }
    const rows = (packet.fields ?? []).map(field => {
      const converted = field.converted_value;
      const numericValue = typeof converted === 'number'
        ? converted
        : typeof converted === 'string' && converted.trim() !== ''
          ? Number(converted)
          : NaN;
      const value = converted === undefined
        ? `<span class="mono">${show(field.raw_value)}</span> <small>(raw)</small>`
        : Number.isFinite(numericValue)
          ? num(numericValue, String(converted))
          : show(converted);
      const label = esc(field.field ?? `field_${field.index}`);
      return `<tr><th scope="row">${label}</th><td>${value}</td><td>${field.unit ? esc(field.unit) : 'non disponibile'}</td></tr>`;
    });
    return `<h2>Overview: ultimo record FoxTelem (${foxdbType(packet)})</h2>` +
      `${kv([
        ['Report', show(packet.report_date)],
        ['Reset', show(packet.reset_count)],
        ['Uptime', show(packet.uptime)],
        ['Profilo', show(packet.layout_profile)],
      ])}` +
      `<p class="note">Valori raw conservati; verranno mostrati insieme a RT, MIN e MAX quando il profilo corrispondente è disponibile.</p>` +
      table('Valori telemetrici', ['Campo', 'Valore', 'Unità'], rows);
  }
  return `<h2>Overview: ultimo frame AX.25</h2>` +
    `${kv([
      ['Ricevuto', show(packet.received_at)],
      ['Destinazione', show(packet.destination)],
      ['Sorgente', show(packet.source)],
      ['Decodifica header', show(packet.decode_status)],
    ])}` +
    `<h3>Telemetria CubeSatSim</h3>${rfTelemetry(packet.telemetry)}` +
    `<h3>Informazione</h3>${pre(packet.information_text)}`;
};

V.cameraImage = () => `<h2>Immagini via SSH</h2>
  <p class="note">Lo scatto di prova legge il JPEG prodotto direttamente dalla camera. L'immagine SSDV in trasmissione legge la foto sorgente che CubeSatSim codifica in blocchi da trasmettere; non è una ricezione via radio.</p>
  <div id="camera-image-controls">
    <button type="button" data-camera-image-kind="test" ${S.cameraImageLoading ? 'disabled' : ''}>Fetch scatto di prova</button>
    <button type="button" data-camera-image-kind="transmitting" ${S.cameraImageLoading ? 'disabled' : ''}>Fetch immagine SSDV in trasmissione</button>
  </div>
  <p id="camera-image-status" role="status">${esc(S.cameraImageStatus)}</p>
  ${S.cameraImageUrl
    ? `<p class="note">${esc(S.cameraImageLabel)}</p><img class="camera-image" src="${esc(S.cameraImageUrl)}" alt="${esc(S.cameraImageLabel)}">`
    : absent('nessuna immagine caricata')}`;

// ---------- shell
function render() {
  const badge = source.kind === 'ssh' ? 'SSH ONLY' : source.kind === 'rf' ? 'RF ONLY' : 'DEMO / FIXTURE: dati NON live';
  $('badge').className = 'badge' + (source.kind === 'fixture' ? '' : ' live');
  $('badge').textContent = badge;
  $('srcline').textContent = source.kind === 'rf'
    ? `sorgente: ${S.rfStatus.receiver ?? 'stream RF'}`
    : source.kind === 'ssh'
      ? 'sorgente: snapshot remoto via SSH'
      : `sorgente: fixtures/${S.fixture}.json`;
  $('mode').value = source.mode;
  $('fixwrap').hidden = source.kind !== 'fixture';
  const tabs = visibleTabs();
  $('tabs').innerHTML = tabs.map(([id, l]) => `<button role="tab" id="t-${id}" aria-selected="${id === S.tab}" aria-controls="view" tabindex="${id === S.tab ? 0 : -1}" data-tab="${id}">${esc(l)}</button>`).join('');
  $('view').setAttribute('aria-labelledby', 't-' + S.tab);
  $('view').innerHTML = source.kind === 'ssh' && S.tab === 'camera'
    ? V.cameraImage()
    : S.err
      ? `<div class="banner" role="alert"><strong>Caricamento snapshot fallito.</strong><br>${esc(S.err)}</div>`
    : source.kind === 'rf'
      ? S.tab === 'json' ? V.json(S.snap) : S.tab === 'rf' ? V.rf(S) : V.rfOverview(S)
      : S.snap ? V[S.tab](S.snap) : 'Caricamento';
  if (S.tab === 'json' && S.snap) {
    $('copy').onclick = async () => { try { await navigator.clipboard.writeText(JSON.stringify(S.snap, null, 2)); $('copied').textContent = 'Copiato.'; } catch (e) { $('copied').textContent = 'Copia non riuscita: ' + e.message; } };
    $('dl').onclick = () => { const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([JSON.stringify(S.snap, null, 2)], { type: 'application/json' })); a.download = 'snapshot.json'; a.click(); };
  }
  renderLoggingControls();
  renderFoxDBProfileControls();
}
async function load() {
  if (stopRf) {
    stopRf();
    stopRf = null;
  }
  if (source.kind === 'rf') {
    S.err = null;
    S.rfEvents = [];
    S.rfStatus = { status: 'connecting' };
    const updateSnapshot = () => {
      S.snap = {
        schema: 'cubesatsim.hil.rf.v1',
        transport: 'rf',
        receiver: S.rfStatus.receiver ?? 'RF',
        status: S.rfStatus,
        events: S.rfEvents,
      };
      render();
    };
    updateSnapshot();
    stopRf = source.subscribe({
      onStatus: statusUpdate => {
        S.rfStatus = statusUpdate;
        void appendLogRecord('receiver_status', statusUpdate);
        updateSnapshot();
      },
      onPacket: packet => {
        void appendLogRecord('rf_record', packet);
        S.rfEvents.push(packet);
        if (S.rfEvents.length > 100) S.rfEvents.shift();
        updateSnapshot();
      },
    });
    return;
  }
  if (source.kind === 'ssh' && sshLoadInFlight) return;
  if (source.kind === 'ssh') sshLoadInFlight = true;
  try {
    S.snap = await source.load(S.fixture);
    S.err = null;
    if (source.kind === 'ssh') await appendLogRecord('ssh_snapshot', S.snap);
  } catch (e) {
    S.snap = null;
    S.err = String(e.message ?? e);
    if (source.kind === 'ssh') {
      await appendLogRecord('ssh_error', {
        error: S.err,
        captured_at: new Date().toISOString(),
      });
    }
  } finally {
    if (source.kind === 'ssh') sshLoadInFlight = false;
  }
  render();
}
$('view').addEventListener('click', event => {
  const button = event.target.closest('[data-camera-image-kind]');
  if (button) void loadCameraImage(button.dataset.cameraImageKind);
});
async function loadCameraImage(kind) {
  if (S.cameraImageLoading) return;
  const imageOptions = {
    test: {
      endpoint: '/api/hil/v1/camera/image/test',
      label: 'Scatto di prova della camera',
    },
    transmitting: {
      endpoint: '/api/hil/v1/camera/image/transmitting',
      label: 'Immagine sorgente della trasmissione SSDV',
    },
  };
  const option = imageOptions[kind];
  if (!option) return;
  S.cameraImageLoading = true;
  S.cameraImageStatus = `Recupero: ${option.label}...`;
  render();
  try {
    const response = await fetch(option.endpoint, { cache: 'no-store' });
    if (!response.ok) {
      const result = await response.json().catch(() => ({}));
      throw new Error(result.error ?? `HTTP ${response.status}`);
    }
    const image = await response.blob();
    const imageUrl = URL.createObjectURL(image);
    if (S.cameraImageUrl) URL.revokeObjectURL(S.cameraImageUrl);
    S.cameraImageUrl = imageUrl;
    S.cameraImageLabel = option.label;
    S.cameraImageStatus = `JPEG ricevuto (${image.size} byte).`;
  } catch (error) {
    S.cameraImageStatus = `Errore: ${error.message}`;
  } finally {
    S.cameraImageLoading = false;
    render();
  }
}
$('tabs').addEventListener('click', e => { const t = e.target.closest('[data-tab]'); if (t) { S.tab = t.dataset.tab; location.hash = S.tab; render(); } });
$('tabs').addEventListener('keydown', e => {
  const tabs = visibleTabs();
  const i = tabs.findIndex(t => t[0] === S.tab), d = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
  if (d) { S.tab = tabs[(i + d + tabs.length) % tabs.length][0]; render(); $('t-' + S.tab).focus(); }
});
$('mode').innerHTML = MODES.map(([key, label]) => `<option value="${key}">${esc(label)}</option>`).join('');
$('mode').value = source.mode;
$('mode').onchange = async e => {
  if (S.logging.active) {
    try {
      S.logging = await loggingRequest('stop');
      updateLoggingPoll();
    } catch (error) {
      S.logging.error = error.message;
      renderLoggingControls();
      return;
    }
  }
  const url = new URL(location.href);
  url.searchParams.set('mode', e.target.value);
  url.searchParams.delete('source');
  location.href = url.toString();
};
$('fixture').innerHTML = FIXTURES.map(([k, l]) => `<option value="${k}">${esc(l)}</option>`).join('');
$('fixture').onchange = e => { S.fixture = e.target.value; load(); };
$('near').oninput = render;
$('reload').onclick = load;
$('log-start').onclick = async () => {
  try {
    S.logging = await loggingRequest('start', { source_mode: source.mode });
    S.logging.error = null;
    updateLoggingPoll();
    renderLoggingControls();
    if (source.kind === 'ssh') await load();
  } catch (error) {
    S.logging.error = error.message;
    renderLoggingControls();
  }
};
$('log-stop').onclick = async () => {
  try {
    S.logging = await loggingRequest('stop');
    S.logging.error = null;
    updateLoggingPoll();
  } catch (error) {
    S.logging.error = error.message;
  }
  renderLoggingControls();
};
$('foxdb-profile-files').onchange = () => {
  const files = $('foxdb-profile-files').files;
  $('foxdb-profile-import').disabled = !files?.length;
  $('foxdb-profile-status').textContent = '';
};
$('foxdb-profile-import').onclick = async () => {
  const files = Array.from($('foxdb-profile-files').files ?? []);
  if (!files.length) return;
  const button = $('foxdb-profile-import');
  button.disabled = true;
  $('foxdb-profile-status').textContent = 'Importazione profili in corso.';
  try {
    const uploads = await Promise.all(files.map(async file => ({
      name: file.name,
      content: await file.text(),
    })));
    const response = await fetch('/api/hil/v1/foxdb/profiles/import', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ files: uploads }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error ?? `HTTP ${response.status}`);
    const profileText = result.profiles
      .map(profile => `${profile.name} (${profile.field_count} fields)`)
      .join(', ');
    $('foxdb-profile-status').textContent = `Profili importati: ${profileText}. Aggiorno lo stream RF.`;
    $('foxdb-profile-files').value = '';
    await load();
  } catch (error) {
    $('foxdb-profile-status').textContent = `Import failed: ${error.message}`;
  } finally {
    button.disabled = !$('foxdb-profile-files').files?.length;
  }
};
if (visibleTabs().some(t => t[0] === location.hash.slice(1))) S.tab = location.hash.slice(1);
window.addEventListener('pagehide', () => {
  if (stopRf) stopRf();
  if (S.cameraImageUrl) URL.revokeObjectURL(S.cameraImageUrl);
  if (S.logging.active) {
    navigator.sendBeacon(
      '/api/hil/v1/log/stop',
      new Blob(['{}'], { type: 'application/json' }),
    );
  }
});
async function initialize() {
  try {
    const response = await fetch('/api/hil/v1/log/status', { cache: 'no-store' });
    if (!response.ok) throw new Error(`logging status: HTTP ${response.status}`);
    S.logging = await response.json();
    updateLoggingPoll();
  } catch (error) {
    S.logging.error = error.message;
  }
  renderLoggingControls();
  await load();
}
initialize();
