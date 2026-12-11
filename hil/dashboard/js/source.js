// Data layer, kept apart from the UI. The UI only calls source.load().
// LIVE endpoint is PROPOSED, NOT IMPLEMENTED: GET /api/hil/v1/snapshot -> the same JSON schema.
export const FIXTURES = [
  ['demo', 'Demo: snapshot tipico'],
  ['bus3-scan', 'Demo: bus 3 con 0x08–0x77'],
  ['ssh-fail', 'Demo: SSH fallito'],
  ['minimal', 'Demo: campi opzionali assenti'],
];
export class FixtureSource {
  kind = 'fixture';
  async load(name = 'demo') {
    const r = await fetch(`fixtures/${encodeURIComponent(name)}.json`, { cache: 'no-store' });
    if (!r.ok) throw new Error(`fixture ${name}: HTTP ${r.status}`);
    return r.json();
  }
}
export class HttpSource {
  kind = 'live';
  constructor(url = '/api/hil/v1/snapshot') { this.url = url; }
  async load() {
    const r = await fetch(this.url, { cache: 'no-store' });
    if (!r.ok) throw new Error(`endpoint ${this.url}: HTTP ${r.status} (endpoint non ancora disponibile?)`);
    return r.json();
  }
}
// ?source=live selects the future endpoint; default is the fixture.
export const createSource = (params = new URLSearchParams(location.search)) =>
  params.get('source') === 'live' ? new HttpSource() : new FixtureSource();
