/* flightsearch.js - FLIGHT SEARCH: the recorded flights (/api/flights; the flight log keeps 2 years, the
 * replay 30 days) by registration, ICAO24 or callsign (as the FILTER: several words, * = any characters,
 * ICAO24 ranges; empty = every flight, at most 31 days), TODAY (UTC midnight until now), one DAY, a RANGE
 * (UTC) or ALL (the whole log; needs a search word). Newest first, at most 500.
 * A row: that flight's track on the scope (from the replay; an older flight: its light track from the
 * log, one point every 30 s), brought into view when it is off the scope; again: off. ▶ (only while the
 * replay of the flight exists) replays it: from 5 min before its EFHK landing / 2 min before its
 * departure, otherwise from when it was first seen.
 * Desktop: a window on the scope (WINDOWS → FLIGHT SEARCH; place, size, words and choices remembered).
 * App (/app): the Search page (☰ → Search); app.js shows it and gets the taps through FlightSearchHooks.
 * Both use the same element ids (fsQuery, fsGo, [data-fsmode], fsWhenDay, fsWhenRange, fsCount, fsBody).
 */
(function () {
  const $ = id => document.getElementById(id);
  const APP = !!window.RADAR_APP;
  const win = APP ? $('vSearch') : $('fsWindow');
  const cb = $('fsOn');
  if (!win || (!APP && (!cb || typeof AtcWindow === 'undefined'))) return;
  const body = $('fsBody'), count = $('fsCount'), q = $('fsQuery');
  const ls = (k, v) => { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (_) { return null; } };
  const esc = t => String(t ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  const pad = n => String(n).padStart(2, '0');
  const hhmm = t => { const d = new Date(t * 1000); return pad(d.getUTCHours()) + ':' + pad(d.getUTCMinutes()); };
  const ddmm = t => { const d = new Date(t * 1000); return pad(d.getUTCDate()) + '.' + pad(d.getUTCMonth() + 1) + '.'; };
  const ddmmyy = t => { const d = new Date(t * 1000); return ddmm(t) + String(d.getUTCFullYear()).slice(2); };
  const WD = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const dayStart = t => Math.floor(t / 86400) * 86400;
  const hasAc = icao => typeof window.radarHasAircraft === 'function' && window.radarHasAircraft(icao);
  const hooks = () => window.FlightSearchHooks || {};

  const aw = APP ? null : AtcWindow.make(win, { key: 'fsGeom', head: win.querySelector('.wn-head') });
  const MODES = ['today', 'day', 'range', 'all'];
  let mode = MODES.includes(ls('fsMode')) ? ls('fsMode') : 'today';
  let on = APP ? false : ls('fsOn') === '1';
  let seq = 0, selKey = null, liveTimer = null, last = null, first = null, info = null, built = false;
  let flagOn = ls('fsFlag') === '1';
  const flagOk = () => !!($('rpfOn') && $('rpfOn').checked && $('mgfOn') && $('mgfOn').checked);
  const flagged = () => flagOk() && flagOn;
  function markFlag() {
    const seg = $('fsFlagSeg');
    if (!seg) return;
    seg.hidden = !flagOk();
    $('fsFlag').classList.toggle('on', flagOn);
  }
  q.value = ls('fsQ') || '';

  // ---- the time choices: month + day lists (2 years), HH:MM lists ----
  const sel = (id, title) => `<select id="${id}" title="${title}"></select>`;
  function buildLists() {
    if (built) return;
    built = true;
    $('fsWhenDay').innerHTML = sel('fsDayMo', 'Month') + sel('fsDayDd', 'Day (UTC)');
    $('fsWhenRange').innerHTML = `<span class="fs-pt">${sel('fsFromMo', 'From: month')}${sel('fsFromDd', 'day')}${sel('fsFromH', 'hour')}:${sel('fsFromMi', 'minute')}</span>` +
      `<span class="fs-dash">–</span><span class="fs-pt">${sel('fsToMo', 'To: month')}${sel('fsToDd', 'day')}${sel('fsToH', 'hour')}:${sel('fsToMi', 'minute')} Z</span>`;
    const opts = (el, list) => { el.innerHTML = list.map(([v, t]) => `<option value="${v}">${t}</option>`).join(''); };
    for (const id of ['fsFromH', 'fsToH']) opts($(id), Array.from({ length: 24 }, (_, i) => [i, pad(i)]));
    for (const id of ['fsFromMi', 'fsToMi']) opts($(id), Array.from({ length: 60 }, (_, i) => [i, pad(i)]));
    const now = new Date();
    for (const [id, v] of [['fsFromH', 0], ['fsFromMi', 0], ['fsToH', now.getUTCHours()], ['fsToMi', now.getUTCMinutes()]]) {
      const s = ls(id); $(id).value = s != null ? s : v;
    }
    win.querySelectorAll('.fs-when select').forEach(s => s.addEventListener('change', () => {
      ls(s.id, s.value);
      if (/Mo$/.test(s.id)) fillDays(s.id.replace(/Mo$/, ''));
      search();
    }));
  }
  // months from the oldest flight to now; the day list of the chosen month
  function fillMonths() {
    const now = Date.now() / 1000, a = new Date((first || now) * 1000), b = new Date(now * 1000);
    const list = [];
    let y = b.getUTCFullYear(), m = b.getUTCMonth();
    while ((y > a.getUTCFullYear() || (y === a.getUTCFullYear() && m >= a.getUTCMonth())) && list.length < 30) {
      list.push([`${y}-${pad(m + 1)}`, `${MON[m]} ${y}`]);
      if (--m < 0) { m = 11; y--; }
    }
    for (const p of ['fsDay', 'fsFrom', 'fsTo']) {
      const el = $(p + 'Mo'), keep = el.value || ls(p + 'Mo');
      el.innerHTML = list.map(([v, t]) => `<option value="${v}">${t}</option>`).join('');
      el.value = list.some(x => x[0] === keep) ? keep : list[0][0];
      fillDays(p);
    }
  }
  function fillDays(p) {
    const mo = $(p + 'Mo').value, el = $(p + 'Dd');
    if (!mo) return;
    const [y, m] = mo.split('-').map(Number), now = Date.now() / 1000;
    const n = new Date(Date.UTC(y, m, 0)).getUTCDate(), o = [];
    for (let d = n; d >= 1; d--) {
      const t = Date.UTC(y, m - 1, d) / 1000;
      if (t > now || (first && t + 86400 <= dayStart(first))) continue;
      o.push([d, `${pad(d)} ${WD[new Date(t * 1000).getUTCDay()]}`]);
    }
    if (!o.length) o.push([1, '01']);
    const keep = el.value || ls(p + 'Dd');
    el.innerHTML = o.map(([v, t]) => `<option value="${v}">${t}</option>`).join('');
    el.value = o.some(x => String(x[0]) === String(keep)) ? keep : o[0][0];
  }
  const dayOf = p => { const [y, m] = $(p + 'Mo').value.split('-').map(Number); return Date.UTC(y, m - 1, +$(p + 'Dd').value) / 1000; };
  function markMode() {
    win.querySelectorAll('[data-fsmode]').forEach(b => b.classList.toggle('on', b.dataset.fsmode === mode));
    $('fsWhenDay').hidden = mode !== 'day';
    $('fsWhenRange').hidden = mode !== 'range';
  }
  function span() {
    const now = Math.floor(Date.now() / 1000);
    if (mode === 'today') return [dayStart(now), now];
    if (mode === 'all') return [Math.max(first || now, now - ((info && info.log_days) || 731) * 86400), now];
    if (mode === 'day') { const t = dayOf('fsDay'); return [t, t + 86399]; }
    return [dayOf('fsFrom') + 3600 * +$('fsFromH').value + 60 * +$('fsFromMi').value,
            dayOf('fsTo') + 3600 * +$('fsToH').value + 60 * +$('fsToMi').value + 59];
  }
  const spanTxt = (a, b) => mode === 'today' ? `today ${ddmm(a)} 00:00–${hhmm(b)}Z`
    : mode === 'day' ? `${WD[new Date(a * 1000).getUTCDay()]} ${ddmmyy(a)}`
    : mode === 'all' ? `all since ${ddmmyy(a)}` : `${ddmmyy(a)} ${hhmm(a)} – ${ddmmyy(b)} ${hhmm(b)}Z`;

  // ---- search ----
  function msg(t) { count.textContent = ''; body.innerHTML = `<p class="${APP ? 'app-none' : 'wx-none'}">${t}</p>`; last = null; }
  async function search() {
    const [a, b] = span(), words = q.value.trim();
    ls('fsQ', words);
    if (b < a) return msg('The end of the range is before its start.');
    const fl = flagged();
    if (mode === 'all' && !fl && !words.replace(/[\s,;*]/g, '')) return msg('ALL needs a registration, ICAO24 or callsign (e.g. OH-LVA, FIN*).');
    const my = ++seq;
    count.textContent = 'Searching…';
    try {
      const r = await fetch(`/api/flights?q=${encodeURIComponent(words)}&from=${a}&to=${b}${fl ? '&f=1' : ''}`);
      const d = await r.json();
      if (my !== seq) return;
      if (!r.ok || d.error) return msg(esc(d.error || 'Search failed (HTTP ' + r.status + ').'));
      last = { d, a, b, words, fl };
      render();
      if (hooks().changed) hooks().changed();
    } catch (_) {
      if (my === seq) msg('Radar server not reachable.');
    }
  }
  function evTxt(f) {
    return (f.ev || []).map(e => `${e[1] === 'arr' ? 'ARR' : 'DEP'}${e[2] ? ' ' + e[2] : ''} ${hhmm(e[0])}${e[3] ? ' GA' + (e[3] > 1 ? e[3] : '') : ''}`).join(', ');
  }
  function summary() {
    if (!last) return '';
    const { d, a, b, words, fl } = last, n = (d.flights || []).length;
    return `${n}${d.more ? '+' : ''} flight${n === 1 ? '' : 's'} · ${spanTxt(a, b)}${words ? ' · ' + words : ''}${fl ? ' · flagged' : ''}`;
  }
  function render() {
    if (!last) return;
    const { d, words } = last, fl = d.flights || [];
    const n = fl.length, old = fl.some(f => !f.replay);
    count.innerHTML = esc(summary()) +
      (d.more ? ' · <span class="fs-note">only the newest 500: narrow the search</span>' : '') +
      (old && window.Replay ? ` · ▶ for the last ${d.replay_days || 30} days` : '') +
      (d.note ? ` · <span class="fs-note">${esc(d.note)}</span>` : '') +
      (d.pending && d.pending.length ? ` · <span class="fs-note">still indexing ${d.pending.map(x => x.slice(8, 10) + '.' + x.slice(5, 7) + '.').join(' ')}: try again in a few minutes</span>` : '');
    if (!n) { body.innerHTML = `<p class="${APP ? 'app-none' : 'wx-none'}">No flights found${words ? ' for ' + esc(words) : ''}.</p>`; return; }
    const rp = !!window.Replay;
    let html;
    if (APP) {
      html = '<table class="app-tbl fs-tbl"><tbody>';
      fl.forEach((f, i) => {
        const ev = evTxt(f);
        html += `<tr data-i="${i}"><td class="fs-l"><div class="fs-l1"><span class="cs">${esc(f.cs || f.reg || f.icao)}</span> ${esc(f.cs ? f.reg || '' : '')} <span class="fs-ty">${esc(f.type || '')}</span>${ev ? ` <span class="fs-ev">${esc(ev)}</span>` : ''}</div>` +
                `<div class="fs-l2">${ddmmyy(f.first)} ${hhmm(f.first)}–${hhmm(f.last)}Z · ${esc(f.icao)}</div></td>` +
                (rp ? (f.replay ? `<td class="app-trp" aria-label="Replay this flight">▶</td>` : '<td></td>') : '') + '</tr>';
      });
    } else {
      html = '<table class="tr-table"><thead><tr>' + (rp ? '<th></th>' : '') + '<th>DATE</th><th>UTC</th><th>CALLSIGN</th><th>REG</th><th>ICAO24</th><th>TYPE</th><th>EFHK</th></tr></thead><tbody>';
      fl.forEach((f, i) => {
        html += `<tr data-i="${i}" title="${esc(f.icao)} · seen ${hhmm(f.first)}–${hhmm(f.last)}Z${f.replay ? '' : ' · track: one point every 30 s'}">` +
          (rp ? (f.replay ? `<td class="tr-rp fs-rp" title="Replay this flight">▶</td>` : '<td class="fs-rp"></td>') : '') +
          `<td>${ddmmyy(f.first)}</td><td>${hhmm(f.first)}–${hhmm(f.last)}</td><td class="tr-cs">${esc(f.cs || '')}</td><td>${esc(f.reg || '')}</td>` +
          `<td>${esc(f.icao)}</td><td>${esc(f.type || '')}</td><td class="fs-ev">${esc(evTxt(f))}</td></tr>`;
      });
    }
    body.innerHTML = html + '</tbody></table>';
    markLive();
  }
  // rows of aircraft on the scope now are marked; the row whose track is shown is highlighted
  function markLive(check) {
    const shown = typeof window.radarTrackShown === 'function' ? window.radarTrackShown() : null;
    if (check && selKey && shown !== selKey.split('|')[0]) selKey = null;    // removed on the scope (Esc, click)
    const now = Date.now() / 1000, fl = last ? last.d.flights || [] : [];
    body.querySelectorAll('tr[data-i]').forEach(tr => {
      const f = fl[+tr.dataset.i];
      if (!f) return;
      tr.classList.toggle('live', f.last > now - 180 && hasAc(f.icao));
      tr.classList.toggle('sel', f.icao + '|' + f.first === selKey);
      const cs = tr.querySelector(APP ? '.cs' : '.tr-cs');
      if (cs && typeof window.radarMarkCs === 'function') window.radarMarkCs(cs, f.icao);
    });
  }
  let noteTimer = null;
  function note(txt) {
    if (APP && hooks().toast) { hooks().toast(txt); return; }
    const old = count.dataset.keep ?? count.innerHTML;
    count.dataset.keep = old; count.textContent = txt;
    clearTimeout(noteTimer);
    noteTimer = setTimeout(() => { count.innerHTML = count.dataset.keep; delete count.dataset.keep; }, 4000);
  }
  function replayFlight(f) {
    const ev = (f.ev || [])[0];
    if (hooks().replay) hooks().replay();
    if (ev) window.Replay.start(ev[0] - (ev[1] === 'arr' ? 300 : 120), { sel: f.icao, center: [window.RADAR_CENTER.lat, window.RADAR_CENTER.lon], range: 20, play: true });
    else window.Replay.start(f.first, { sel: f.icao, center: f.la0 != null ? [f.la0, f.lo0] : null, range: 30, play: true });
  }
  body.addEventListener('click', async e => {
    const tr = e.target.closest('tr[data-i]');
    if (!tr || !last) return;
    const f = (last.d.flights || [])[+tr.dataset.i];
    if (!f) return;
    if ((e.target.closest('.tr-rp') || e.target.closest('.app-trp')) && window.Replay && f.replay) { replayFlight(f); return; }
    if (typeof window.radarShowTrack !== 'function') return;
    const key = f.icao + '|' + f.first;
    if (key === selKey && !APP) { selKey = null; window.radarClearTrack(); markLive(); return; }   // second click: off
    selKey = key; markLive();
    const tag = `${f.cs || f.reg || f.icao} ${ddmm(f.first)} ${hhmm(f.first)}–${hhmm(f.last)}`;
    const opt = f.replay ? { span: [f.first, f.last], fit: true }
      : f.id && f.trk ? { src: `/api/flights/track/${f.id}`, fit: true } : null;
    if (!opt) { selKey = null; markLive(); note('No track kept for that flight.'); return; }
    const n = await window.radarShowTrack(f.icao, f.first, tag, opt);
    if (selKey !== key) return;
    if (!n) { selKey = null; markLive(); note('No positions recorded for that flight.'); return; }
    if (hooks().track) hooks().track(tag);
  });

  // ---- choices ----
  win.querySelectorAll('[data-fsmode]').forEach(b => b.addEventListener('click', () => {
    mode = b.dataset.fsmode; ls('fsMode', mode); markMode(); search();
  }));
  $('fsGo').addEventListener('click', search);
  if ($('fsFlag')) {
    $('fsFlag').addEventListener('click', () => { flagOn = !flagOn; ls('fsFlag', flagOn ? '1' : '0'); markFlag(); search(); });
    ['rpfOn', 'mgfOn'].forEach(id => { const c = $(id); if (c) c.addEventListener('change', () => {
      const was = last && last.fl;
      markFlag();
      if (last && !!was !== flagged()) search();
    }); });
  }
  q.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); if (APP) q.blur(); search(); } e.stopPropagation(); });
  q.addEventListener('keyup', e => e.stopPropagation());

  async function loadRange() {
    try {
      info = await (await fetch('/api/flights/range', { cache: 'no-store' })).json();
      first = info.first || null;
      if (!last) body.innerHTML = `<p class="${APP ? 'app-none' : 'wx-none'}">Search the flights recorded by the radar within ${Math.round(info.range_nm || 150)} NM of EFHK: ` +
        `the last ${Math.round((info.log_days || 731) / 365)} years (replay ▶ for the last ${info.replay_days || 30} days).</p>`;
    } catch (_) { /* this month only */ }
    fillMonths();
  }
  function open() {
    buildLists(); markMode(); markFlag();
    loadRange().then(() => { if (!last) search(); });
    clearInterval(liveTimer);
    liveTimer = setInterval(() => markLive(true), 2000);
    if (!APP) setTimeout(() => q.focus(), 0);
  }
  function close() { clearInterval(liveTimer); liveTimer = null; }
  function setOn(v) {
    on = v; cb.checked = v; ls('fsOn', v ? '1' : '0');
    if (v) { aw.show(); open(); } else { aw.hide(); close(); }
  }
  markMode();
  if (APP) {
    window.FlightSearch = { open, close, summary: () => last ? summary() : 'REG · ICAO24 · callsign' };
  } else {
    cb.addEventListener('change', () => setOn(cb.checked));
    $('fsClose').addEventListener('click', () => setOn(false));
    setOn(on);
  }
})();
