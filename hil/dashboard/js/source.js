// Data layer, kept apart from the UI. The UI only calls source.load().
export const MODES = [
  ['demo', 'Demo / fixture'],
  ['ssh', 'SSH ONLY'],
  ['rf', 'RF ONLY'],
];
export const FIXTURES = [
  ['demo', 'Demo: snapshot tipico'],
  ['bus3-scan', 'Demo: bus 3 con 0x08–0x77'],
  ['ssh-fail', 'Demo: SSH fallito'],
  ['minimal', 'Demo: campi opzionali assenti'],
];
export class FixtureSource {
  kind = 'fixture';
  mode = 'demo';
  async load(name = 'demo') {
    const r = await fetch(`fixtures/${encodeURIComponent(name)}.json`, { cache: 'no-store' });
    if (!r.ok) throw new Error(`fixture ${name}: HTTP ${r.status}`);
    return r.json();
  }
}
export class SSHSource {
  kind = 'ssh';
  mode = 'ssh';
  constructor(url = '/api/hil/v1/ssh/snapshot') { this.url = url; }
  async load() {
    const r = await fetch(this.url, { cache: 'no-store' });
    if (!r.ok) throw new Error(`endpoint ${this.url}: HTTP ${r.status}`);
    return r.json();
  }
}
export class RFSource {
  kind = 'rf';
  mode = 'rf';
  constructor(url = '/api/hil/v1/rf/stream') { this.url = url; }
  subscribe({ onPacket, onStatus }) {
    const stream = new EventSource(this.url);
    let status = 'connecting';
    stream.addEventListener('packet', event => {
      try { onPacket(JSON.parse(event.data)); }
      catch (error) { onStatus({ status: 'invalid_event', error: error.message }); }
    });
    stream.addEventListener('status', event => {
      try {
        const update = JSON.parse(event.data);
        status = update.status;
        onStatus(update);
      }
      catch (error) { onStatus({ status: 'invalid_status', error: error.message }); }
    });
    stream.onerror = () => {
      if (status !== 'unavailable' && status !== 'disconnected') {
        status = 'reconnecting';
        onStatus({ status });
      }
    };
    return () => stream.close();
  }
}
export const createSource = (params = new URLSearchParams(location.search)) => {
  const mode = params.get('mode') ?? (params.get('source') === 'live' ? 'ssh' : 'demo');
  if (mode === 'ssh') return new SSHSource();
  if (mode === 'rf') return new RFSource();
  return new FixtureSource();
};
