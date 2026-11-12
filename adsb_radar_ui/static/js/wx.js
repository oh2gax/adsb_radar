/* wx.js - the METAR & TAF window on the scope (/api/wx?icao=XXXX).
 *
 * Sidebar "METAR & TAF": an ICAO code (EFHK by default), Apply and Show. The window
 * opens at the top right of the scope; drag it by its title bar, resize it from the
 * lower-right corner (atcwin.js). Position, size, airport and on/off are remembered.
 * The reports come from the same NOAA source as MODE-S Wind (the server fetches them at
 * most every 10 minutes); the window asks again every 2 minutes while it is open.
 * Tab REPORTS: the pilot reports (ARS / WXREP / SIGMET) and the METARs with a windshear group of the
 * last 12 / 24 h from MODE-S Wind (reports.js); a red dot on the tab and in the sidebar marks a new
 * report near EFHK.
 * Tab SNOWTAM: the runway conditions of the window's airport (snowtam.js); a dot marks a changed SNOWTAM.
 */
(function () {
  const win = document.getElementById('wxWindow');
  const body = document.getElementById('wxBody');
  const title = document.getElementById('wxTitle');
  const head = win && win.querySelector('.wx-head');
  const cb = document.getElementById('wxOn');
  const inp = document.getElementById('wxIcaoInput');
  const btn = document.getElementById('applyWx');
  if (!win || !body || !cb || !inp || typeof AtcWindow === 'undefined') return;

  const ls = (k, v) => { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (_) { return null; } };
  const ICAO_RE = /^[A-Z][A-Z0-9]{3}$/;
  let icao = (ls('wxIcao') || 'EFHK').toUpperCase();
  if (!ICAO_RE.test(icao)) icao = 'EFHK';
  let on = ls('wxOn') === '1';
  let timer = null, last = null;
  inp.value = icao;
  cb.checked = on;

  const esc = t => String(t).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

  // "040550Z" -> minutes since that time (UTC; the day of month may be in the previous month)
  function ageMin(ddhhmm) {
    const m = /^(\d{2})(\d{2})(\d{2})Z$/.exec(ddhhmm || '');
    if (!m) return null;
    const now = new Date();
    let t = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), +m[1], +m[2], +m[3]);
    if (t - now.getTime() > 2 * 86400e3) t = Date.UTC(now.getUTCFullYear(), now.getUTCMonth() - 1, +m[1], +m[2], +m[3]);
    return Math.round((now.getTime() - t) / 60000);
  }
  function ageTxt(ddhhmm, oldMin) {
    const a = ageMin(ddhhmm);
    if (a == null) return '';
    const hhmm = ddhhmm.slice(2, 4) + ':' + ddhhmm.slice(4, 6) + 'Z';
    const txt = a < 60 ? `${a} min ago` : a < 48 * 60 ? `${Math.floor(a / 60)} h ${a % 60} min ago` : `${Math.round(a / 1440)} days ago`;
    return `<span class="wx-age${a > oldMin ? ' wx-old' : ''}">${hhmm} · ${txt}</span>`;
  }

  function render(d) {
    if (typeof tab !== 'undefined' && tab !== 'wx') return;
    title.textContent = `METAR & TAF · ${d.icao || icao}`;
    if (d.error) { body.innerHTML = `<p class="wx-none">${esc(d.error)}</p>`; return; }
    const sec = (name, text, time, err, oldMin) =>
      `<div class="wx-sec"><span>${name}</span>${text ? ageTxt(time, oldMin) : ''}</div>` +
      (text ? `<pre class="wx-text">${esc(text)}</pre>`
            : `<p class="wx-none">${err === 'not available' || !err ? `No ${name} for ${esc(d.icao)}` : `${name} not available: ${esc(err)}`}</p>`);
    // a METAR older than 90 min (they come every 30 or 60 min) is marked; a TAF older than 12 h
    body.innerHTML = sec('METAR', d.metar, d.metar_time, d.metar_error, 90) + sec('TAF', d.taf, d.taf_time, d.taf_error, 720);
  }

  async function load() {
    if (!on) return;
    try {
      const r = await fetch(`/api/wx?icao=${encodeURIComponent(icao)}`, { cache: 'no-store' });
      last = await r.json();
      render(last);
    } catch (_) {
      title.textContent = `METAR & TAF · ${icao}`;
      body.innerHTML = '<p class="wx-none">Radar server not reachable.</p>';
    }
  }

  // position and size: shared ATC window behaviour (atcwin.js); default top right of the scope
  const aw = AtcWindow.make(win, { key: 'wxGeom', head });

  // ---- tabs: METAR & TAF / REPORTS ----
  const repEl = document.getElementById('wxRep');
  const repBar = document.getElementById('wxRepBar'), repList = document.getElementById('wxRepList'), repFoot = document.getElementById('wxRepFoot');
  const repDot = document.getElementById('wxRepDot'), sideDot = document.getElementById('wxSideDot'), repN = document.getElementById('wxRepN');
  const R = typeof WxReports !== 'undefined' ? WxReports : null;
  const S = typeof WxSnow !== 'undefined' ? WxSnow : null;
  const snowEl = document.getElementById('wxSnow'), snowBody = document.getElementById('wxSnowBody');
  const snowFoot = document.getElementById('wxSnowFoot'), snowDot = document.getElementById('wxSnowDot');
  let tab = ls('wxTab') === 'rep' && R ? 'rep' : ls('wxTab') === 'snow' && S ? 'snow' : 'wx';
  // the WINDOWS row's dot: a new pilot report near EFHK or a changed SNOWTAM
  const sideDots = () => { if (sideDot) sideDot.hidden = !((R && R.hasNew()) || (S && S.hasNew())); };
  function showTab(t) {
    tab = t; ls('wxTab', t);
    win.querySelectorAll('[data-wxtab]').forEach(b => b.classList.toggle('on', b.dataset.wxtab === t));
    body.hidden = t !== 'wx';
    if (repEl) repEl.hidden = t !== 'rep';
    if (snowEl) snowEl.hidden = t !== 'snow';
    if (t === 'rep') { title.textContent = 'METAR & TAF · REPORTS'; if (R) { R.load(); renderRep(); } }
    else if (t === 'snow') { title.textContent = `METAR & TAF · SNOWTAM ${icao}`; if (S) { S.load(); renderSnow(); } }
    else if (last) render(last); else title.textContent = `METAR & TAF · ${icao}`;
  }
  function renderRep() {
    if (!R) return;
    const list = R.filtered();
    if (repN) repN.textContent = `(${list.length})`;
    const dot = R.hasNew();
    sideDots();
    if (repDot) repDot.hidden = !dot;
    if (tab !== 'rep' || !on || !repEl) return;
    repBar.innerHTML = R.barHtml();
    repList.innerHTML = R.html(list);
    repFoot.innerHTML = R.footer();
    R.markSeen();                                   // shown: no longer new
  }
  function renderSnow() {
    if (!S) return;
    if (snowDot) snowDot.hidden = !S.hasNew();
    sideDots();
    if (tab !== 'snow' || !on || !snowEl) return;
    title.textContent = `METAR & TAF · SNOWTAM ${icao}`;
    snowBody.innerHTML = S.html();
    snowFoot.innerHTML = S.footer();
    S.markSeen();                                   // shown: no longer new
  }
  if (S) { S.setIcao(icao); S.onChange(renderSnow); }
  if (R) {
    R.bindBar(repBar);
    R.onChange(renderRep);
    win.querySelectorAll('[data-wxtab]').forEach(b => b.addEventListener('click', () => showTab(b.dataset.wxtab)));
  } else {
    const tabs = win.querySelector('.wx-tabs'); if (tabs) tabs.hidden = true;
  }
  if (!R && S) win.querySelectorAll('[data-wxtab]').forEach(b => b.addEventListener('click', () => showTab(b.dataset.wxtab)));

  // ---- on / off and the airport ----
  function setOn(v) {
    on = v; cb.checked = v; ls('wxOn', v ? '1' : '0');
    clearInterval(timer); timer = null;
    if (v) {
      aw.show(); load(); showTab(tab);
      timer = setInterval(() => { if (!document.hidden) { load(); if (tab === 'rep' && R) R.load(); } }, 120000);
    }
    else aw.hide();
  }
  window.addEventListener('radar-return', () => { if (on) { load(); if (tab === 'rep' && R) R.load(); } });   // shown again after a pause
  function apply() {
    const v = (inp.value || '').trim().toUpperCase();
    if (!ICAO_RE.test(v)) { inp.classList.add('invalid'); return; }
    inp.classList.remove('invalid');
    inp.value = v;
    const changed = v !== icao;
    icao = v; ls('wxIcao', v);
    if (S) S.setIcao(v);
    if (changed) body.textContent = 'Loading…';
    if (on) load(); else setOn(true);
  }
  btn && btn.addEventListener('click', apply);
  inp.addEventListener('keydown', e => { if (e.key === 'Enter') apply(); });
  cb.addEventListener('change', () => setOn(cb.checked));
  document.getElementById('wxClose').addEventListener('click', () => setOn(false));
  setOn(on);
})();
