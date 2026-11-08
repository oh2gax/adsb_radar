/* flightsearch.js - the FLIGHT SEARCH window: the flights recorded by the replay recorder (30 days, within
 * 150 NM of EFHK; /api/flights) by registration, ICAO24 or callsign (as the FILTER: several words, * = any
 * characters, ICAO24 ranges; empty = all), TODAY (UTC midnight until now), one DAY or a RANGE (UTC).
 * Newest first, at most 500. Click a row: that flight's track on the scope (an aircraft still on the scope
 * is selected instead; a flight off the scope brings the view to it); again: off. ▶ replays it: from 5 min
 * before its EFHK landing / 2 min before its departure, otherwise from when it was first seen.
 * Window: WINDOWS → FLIGHT SEARCH; place, size, search words and choices are remembered.
 */
(function () {
  const $ = id => document.getElementById(id);
  const win = $('fsWindow'), cb = $('fsOn');
  if (!win || !cb || typeof AtcWindow === 'undefined') return;
  const body = $('fsBody'), count = $('fsCount'), q = $('fsQuery');
  const ls = (k, v) => { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (_) { return null; } };
  const esc = t => String(t ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  const pad = n => String(n).padStart(2, '0');
  const hhmm = t => { const d = new Date(t * 1000); return pad(d.getUTCHours()) + ':' + pad(d.getUTCMinutes()); };
  const ddmm = t => { const d = new Date(t * 1000); return pad(d.getUTCDate()) + '.' + pad(d.getUTCMonth() + 1) + '.'; };
  const WD = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  const dayStart = t => Math.floor(t / 86400) * 86400;
  const iso = t => new Date(t * 1000).toISOString().slice(0, 10);
  const fromIso = s => Date.parse(s + 'T00:00:00Z') / 1000;
  const hasAc = icao => typeof window.radarHasAircraft === 'function' && window.radarHasAircraft(icao);

  const aw = AtcWindow.make(win, { key: 'fsGeom', head: win.querySelector('.wn-head') });
  const MODES = ['today', 'day', 'range'];
  let mode = MODES.includes(ls('fsMode')) ? ls('fsMode') : 'today';
  let on = ls('fsOn') === '1';
  let seq = 0, selKey = null, liveTimer = null, days = [], info = null, last = null;
  q.value = ls('fsQ') || '';

  // ---- the time choices ----
  const opts = (el, list, val) => { el.innerHTML = list.map(([v, t]) => `<option value="${v}">${t}</option>`).join(''); if (val != null) el.value = val; };
  const HH = Array.from({ length: 24 }, (_, i) => [i, pad(i)]), MM = Array.from({ length: 60 }, (_, i) => [i, pad(i)]);
  function fillDays() {
    const now = Date.now() / 1000, today = iso(now);
    const list = days.length ? days.slice() : [today];
    if (!list.includes(today)) list.push(today);
    const o = list.sort().reverse().map(d => { const t = fromIso(d); return [d, `${WD[new Date(t * 1000).getUTCDay()]} ${ddmm(t)}`]; });
    for (const id of ['fsDay', 'fsFromD', 'fsToD']) {
      const el = $(id), keep = el.value || ls(id);
      opts(el, o);
      el.value = o.some(x => x[0] === keep) ? keep : today;
    }
    for (const [id, l] of [['fsFromH', HH], ['fsFromM', MM], ['fsToH', HH], ['fsToM', MM]]) {
      const el = $(id);
      if (!el.options.length) { opts(el, l); const v = ls(id); el.value = v != null ? v : (id === 'fsToH' ? new Date().getUTCHours() : id === 'fsToM' ? new Date().getUTCMinutes() : 0); }
    }
  }
  function markMode() {
    win.querySelectorAll('[data-fsmode]').forEach(b => b.classList.toggle('on', b.dataset.fsmode === mode));
    win.querySelectorAll('.fs-when').forEach(s => { s.hidden = s.dataset.for !== mode; });
  }
  function span() {
    const now = Math.floor(Date.now() / 1000);
    if (mode === 'today') return [dayStart(now), now];
    if (mode === 'day') { const t = fromIso($('fsDay').value); return [t, t + 86399]; }
    const a = fromIso($('fsFromD').value) + 3600 * +$('fsFromH').value + 60 * +$('fsFromM').value;
    const b = fromIso($('fsToD').value) + 3600 * +$('fsToH').value + 60 * +$('fsToM').value + 59;
    return [a, b];
  }
  const spanTxt = (a, b) => mode === 'today' ? `today ${ddmm(a)} 00:00–${hhmm(b)}Z`
    : mode === 'day' ? `${WD[new Date(a * 1000).getUTCDay()]} ${ddmm(a)}` : `${ddmm(a)} ${hhmm(a)} – ${ddmm(b)} ${hhmm(b)}Z`;

  // ---- search ----
  async function search() {
    const [a, b] = span();
    ls('fsQ', q.value.trim());
    if (b < a) { count.textContent = ''; body.innerHTML = '<p class="wx-none">The end of the range is before its start.</p>'; return; }
    if (b - a > 31 * 86400) { count.textContent = ''; body.innerHTML = '<p class="wx-none">At most 31 days at a time.</p>'; return; }
    const my = ++seq;
    count.textContent = 'Searching…';
    try {
      const r = await fetch(`/api/flights?q=${encodeURIComponent(q.value.trim())}&from=${a}&to=${b}`);
      const d = await r.json();
      if (my !== seq) return;
      if (!r.ok || d.error) { count.textContent = ''; body.innerHTML = `<p class="wx-none">${esc(d.error || 'Search failed (HTTP ' + r.status + ').')}</p>`; return; }
      last = { d, a, b, words: q.value.trim() };
      render();
    } catch (_) {
      if (my === seq) { count.textContent = ''; body.innerHTML = '<p class="wx-none">Radar server not reachable.</p>'; }
    }
  }
  function evTxt(f) {
    return (f.ev || []).map(e => `${e[1] === 'arr' ? 'ARR' : 'DEP'}${e[2] ? ' ' + e[2] : ''} ${hhmm(e[0])}${e[3] ? ' GA' + (e[3] > 1 ? e[3] : '') : ''}`).join(', ');
  }
  function render() {
    if (!last) return;
    const { d, a, b, words } = last, fl = d.flights || [];
    const n = fl.length;
    count.innerHTML = `${n}${d.more ? '+' : ''} flight${n === 1 ? '' : 's'} · ${esc(spanTxt(a, b))}${words ? ' · ' + esc(words) : ''}` +
      (d.more ? ' · <span class="fs-note">only the newest 500: narrow the search</span>' : '') +
      (d.pending && d.pending.length ? ` · <span class="fs-note">still indexing ${d.pending.map(x => ddmm(fromIso(x))).join(' ')}: try again in a few minutes</span>` : '');
    if (!n) { body.innerHTML = `<p class="wx-none">No flights found${words ? ' for ' + esc(words) : ''}.</p>`; return; }
    const rp = !!window.Replay;
    let html = '<table class="tr-table"><thead><tr>' + (rp ? '<th></th>' : '') + '<th>DATE</th><th>UTC</th><th>CALLSIGN</th><th>REG</th><th>ICAO24</th><th>TYPE</th><th>EFHK</th></tr></thead><tbody>';
    fl.forEach((f, i) => {
      const tag = `${f.cs || f.reg || f.icao} ${ddmm(f.first)} ${hhmm(f.first)}–${hhmm(f.last)}`;
      const key = f.icao + '|' + f.first;
      html += `<tr data-i="${i}" data-icao="${esc(f.icao)}" data-tag="${esc(tag)}"${key === selKey ? ' class="sel"' : ''} title="${esc(f.icao)} · seen ${hhmm(f.first)}–${hhmm(f.last)}Z">` +
        (rp ? `<td class="tr-rp fs-rp" title="Replay this flight">▶</td>` : '') +
        `<td>${ddmm(f.first)}</td><td>${hhmm(f.first)}–${hhmm(f.last)}</td><td class="tr-cs">${esc(f.cs || '')}</td><td>${esc(f.reg || '')}</td>` +
        `<td>${esc(f.icao)}</td><td>${esc(f.type || '')}</td><td class="fs-ev">${esc(evTxt(f))}</td></tr>`;
    });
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
      const cs = tr.querySelector('.tr-cs');
      if (cs) {
        const c = window.radarRpfCat ? window.radarRpfCat(f.icao) : '';
        cs.classList.toggle('rf', !!c);
        let m = cs.querySelector('.rfc');
        if (c && !m) { m = document.createElement('span'); m.className = 'rfc'; cs.append(' ', m); }
        if (m) { if (c) m.textContent = c; else { if (m.previousSibling && m.previousSibling.nodeType === 3) m.previousSibling.remove(); m.remove(); } }
      }
    });
  }
  let noteTimer = null;
  function note(txt) {
    const old = count.dataset.keep ?? count.innerHTML;
    count.dataset.keep = old; count.textContent = txt;
    clearTimeout(noteTimer);
    noteTimer = setTimeout(() => { count.innerHTML = count.dataset.keep; delete count.dataset.keep; }, 4000);
  }
  body.addEventListener('click', async e => {
    const tr = e.target.closest('tr[data-i]');
    if (!tr || !last) return;
    const f = (last.d.flights || [])[+tr.dataset.i];
    if (!f) return;
    if (e.target.closest('.tr-rp') && window.Replay) {          // ▶: replay this flight
      const ev = (f.ev || [])[0];
      if (ev) window.Replay.start(ev[0] - (ev[1] === 'arr' ? 300 : 120), { sel: f.icao, center: [window.RADAR_CENTER.lat, window.RADAR_CENTER.lon], range: 20, play: true });
      else window.Replay.start(f.first, { sel: f.icao, center: f.la0 != null ? [f.la0, f.lo0] : null, range: 30, play: true });
      return;
    }
    if (typeof window.radarShowTrack !== 'function') return;
    const key = f.icao + '|' + f.first;
    if (key === selKey) { selKey = null; window.radarClearTrack(); markLive(); return; }   // second click: off
    selKey = key; markLive();
    const n = await window.radarShowTrack(f.icao, f.first, tr.dataset.tag, { span: [f.first, f.last], fit: true });
    if (selKey !== key) return;
    if (!n) { selKey = null; markLive(); note('No positions recorded for that flight.'); }
  });

  // ---- choices ----
  win.querySelectorAll('[data-fsmode]').forEach(b => b.addEventListener('click', () => {
    mode = b.dataset.fsmode; ls('fsMode', mode); markMode(); search();
  }));
  win.querySelectorAll('select').forEach(s => s.addEventListener('change', () => { ls(s.id, s.value); search(); }));
  $('fsGo').addEventListener('click', search);
  q.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); search(); } e.stopPropagation(); });
  q.addEventListener('keyup', e => e.stopPropagation());

  async function loadDays() {
    try {
      info = await (await fetch('/api/replay/range', { cache: 'no-store' })).json();
      days = (info.days || []).filter(x => x.minutes > 0).map(x => x.day);
      if (!last) body.innerHTML = `<p class="wx-none">Search the flights recorded by the radar: the last ${info.days_kept || 30} days, within ${Math.round(info.range_nm || 150)} NM of EFHK.</p>`;
    } catch (_) { /* today only */ }
    fillDays();
  }
  function setOn(v) {
    on = v; cb.checked = v; ls('fsOn', v ? '1' : '0');
    clearInterval(liveTimer); liveTimer = null;
    if (v) {
      aw.show(); fillDays(); markMode();
      loadDays().then(() => { if (!last) search(); });
      liveTimer = setInterval(() => markLive(true), 2000);
      setTimeout(() => q.focus(), 0);
    } else aw.hide();
  }
  cb.addEventListener('change', () => setOn(cb.checked));
  $('fsClose').addEventListener('click', () => setOn(false));
  markMode();
  setOn(on);
})();
