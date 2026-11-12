/* snowtam.js - the SNOWTAM (runway conditions) of the METAR & TAF window's airport, for its SNOWTAM tab
 * (desktop wx.js, app app.js): /api/snowtam?icao= (AIS Finland's AD 2 bulletin, the 24 IFR aerodromes of
 * the Helsinki FIR, snowtam.py). One block per runway: RWYCC per third, contaminant, coverage / depth when
 * reported, when it was assessed and how long ago; then the remarks and the message itself. No colours.
 * Checked every 5 minutes. A dot marks a SNOWTAM of the chosen airport that changed since its tab was last
 * seen. In a replay the tab shows the SNOWTAM in force at the replay time (&t=).
 * WxSnow.setIcao(icao), .load(), .html(), .footer(), .hasNew(), .markSeen(), .onChange(fn), .inReplay()
 */
const WxSnow = (function () {
  const ls = (k, v) => { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (_) { return null; } };
  const esc = t => String(t ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const pad = n => String(n).padStart(2, '0');
  const hhmm = t => { const d = new Date(t * 1000); return pad(d.getUTCHours()) + ':' + pad(d.getUTCMinutes()) + 'Z'; };
  const ddmm = t => { const d = new Date(t * 1000); return pad(d.getUTCDate()) + '.' + pad(d.getUTCMonth() + 1) + '.'; };
  function ago(t, now) {
    const m = Math.floor((now - t) / 60);
    if (m < 1) return 'just now';
    if (m < 60) return `${m} min ago`;
    if (m < 1440) return `${Math.floor(m / 60)} h ${m % 60} min ago`;
    return `${Math.floor(m / 1440)} d ${Math.floor((m % 1440) / 60)} h ago`;
  }
  let icao = 'EFHK', data = null, err = null, key = null, busy = false;
  const subs = [];
  const notify = () => subs.forEach(f => { try { f(); } catch (_) {} });
  const replayT = () => (window.Replay && window.Replay.active && typeof radarNow === 'function') ? Math.floor(radarNow() / 1000) : null;

  async function load(force) {
    const t = replayT();
    const k = icao + '|' + (t == null ? 'live' : Math.floor(t / 300));
    if (!force && k === key) return;
    if (busy) return;
    busy = true;
    try {
      const r = await fetch(`/api/snowtam?icao=${encodeURIComponent(icao)}` + (t == null ? '' : `&t=${t}`), { cache: t == null ? 'no-store' : 'default' });
      const d = await r.json();
      if (d.icao !== icao) return;
      data = d; err = null; key = k;
      if (t == null && d.snowtam && ls('snowSeen.' + icao) == null) ls('snowSeen.' + icao, d.snowtam.h);   // first use: not "new"
    } catch (_) {
      err = 'Radar server not reachable.';
    } finally { busy = false; }
    notify();
  }
  function setIcao(i) {
    i = String(i || 'EFHK').toUpperCase();
    if (i === icao && data) return;
    icao = i; data = null; key = null; load(true);
  }
  const inReplay = () => !!(data && data.at != null);
  function hasNew() {
    if (!data || data.at != null || !data.snowtam) return false;
    return data.snowtam.h !== ls('snowSeen.' + icao);
  }
  function markSeen() {
    if (data && data.at == null && data.snowtam && ls('snowSeen.' + icao) !== data.snowtam.h) { ls('snowSeen.' + icao, data.snowtam.h); notify(); }
  }
  function html() {
    if (err) return `<p class="wx-none">${esc(err)}</p>`;
    if (!data) return '<p class="wx-none">Loading…</p>';
    const s = data.snowtam, now = data.at != null ? data.at : Date.now() / 1000;
    let out = `<div class="wx-sec"><span>SNOWTAM ${esc(icao)}${data.name ? ' · ' + esc(data.name) : ''}</span>` +
              (data.at != null ? `<span class="wx-age">REPLAY ${ddmm(data.at)} ${hhmm(data.at)}</span>` : '') + '</div>';
    if (!s) {
      const why = data.none_yet ? 'No SNOWTAM data yet: the first check is made shortly after the server starts.'
        : !data.covered ? `No SNOWTAM for ${esc(icao)}: SNOWTAMs are shown for the 24 IFR aerodromes of the Helsinki FIR.`
        : `No SNOWTAM for ${esc(icao)}.`;
      return out + `<p class="wx-none">${why}</p>`;
    }
    for (const r of s.rwys || []) {
      const thirds = a => (a || []).map(x => x == null ? 'NR' : x).join('/');
      const rep = a => (a || []).some(x => x != null);
      const age = r.t ? (data.at == null ? `<span class="wx-age rp-age" data-t="${r.t}">${ago(r.t, now)}</span>` : `<span class="wx-age">${ago(r.t, now)}</span>`) : '';
      out += `<div class="sn-rw"><div class="sn-h"><b>RWY ${esc(r.rwy)}</b><b>RWYCC ${esc(thirds(r.cc))}</b>` +
             `<span>${r.t ? 'assessed ' + ddmm(r.t) + ' ' + hhmm(r.t) : ''}</span>${age}</div>` +
             `<div class="sn-c">${esc((r.cond || '').split('/').join(' / '))}</div>` +
             (rep(r.cov) || rep(r.depth) || r.width ? `<div class="sn-c">${rep(r.cov) ? 'coverage ' + esc(thirds(r.cov)) + ' %' : ''}` +
               `${rep(r.cov) && rep(r.depth) ? ' · ' : ''}${rep(r.depth) ? 'depth ' + esc(thirds(r.depth)) + ' mm' : ''}` +
               `${r.width ? ' · width ' + r.width + ' m' : ''}</div>` : '') + '</div>';
    }
    if (s.remarks) out += `<div class="wx-sec"><span>REMARKS</span></div><pre class="wx-text">${esc(s.remarks)}</pre>`;
    out += `<div class="wx-sec"><span>MESSAGE</span></div><pre class="wx-text sn-raw">${esc(s.raw)}</pre>`;
    return out;
  }
  function footer() {
    if (!data) return '';
    const c = data.checked ? hhmm(data.checked) : data.since ? hhmm(data.since) : '–';
    return `AIS Finland, www.ais.fi (AD 2 bulletin, IFR aerodromes) · checked ${c} · RWYCC per third of the runway: 6 dry … 0 nil`;
  }
  setInterval(() => { if (!document.hidden) load(true); }, 5 * 60 * 1000);
  setInterval(() => { if (!document.hidden && (replayT() != null || (data && data.at != null))) load(); }, 15000);   // a replay moving on, or back to live
  setTimeout(() => load(true), 1500);
  window.addEventListener('radar-return', () => load(true));          // shown again after a pause (radar.js)
  return { setIcao, load, html, footer, hasNew, markSeen, inReplay, onChange: f => subs.push(f), get icao() { return icao; } };
})();
