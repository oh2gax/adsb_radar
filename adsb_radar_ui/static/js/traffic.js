/* traffic.js - the EFHK traffic window: landings and departures at EFHK from MODE-S Wind's
 * database (/api/efhk_traffic), completed with the radar's own detection (movements.py) where
 * MODE-S Wind has no row. Sidebar "EFHK traffic" → Show. In the window: ARR / DEP /
 * BOTH and 1h / 3h / 6h / 12h / 1d; newest first, a line at each change of the UTC day.
 * Click a row: the track of that flight is drawn on the scope (from tracks.db, 24 h). An aircraft
 * still on the scope also blinks and is selected (its history line follows it); an earlier flight
 * gets a tag at its end. Click the row again (or Esc, or empty scope) to remove it. REG / ICAO24
 * chooses the column after the callsign (the registration by default). Choices, place
 * and size are remembered; the window asks for new rows every 60 s while it is open.
 */
(function () {
  const win = document.getElementById('trWindow');
  const body = document.getElementById('trBody');
  const count = document.getElementById('trCount');
  const cb = document.getElementById('trOn');
  if (!win || !body || !cb || typeof AtcWindow === 'undefined') return;

  const ls = (k, v) => { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (_) { return null; } };
  const KINDS = ['arr', 'dep', 'both'], HOURS = [1, 3, 6, 12, 24];
  let kind = KINDS.includes(ls('trKind')) ? ls('trKind') : 'both';
  let hours = HOURS.includes(+ls('trHours')) ? +ls('trHours') : 3;
  let idCol = ls('trIdCol') === 'icao' ? 'icao' : 'reg';
  let on = ls('trOn') === '1';
  let timer = null, liveTimer = null, seq = 0;
  let flagOn = ls('trFlag') === '1';
  const rpfCb = document.getElementById('rpfOn'), mgfCb = document.getElementById('mgfOn');
  const flagSeg = document.getElementById('trFlagSeg'), flagBtn = document.getElementById('trFlag');
  const flagOk = () => !!(flagSeg && rpfCb && rpfCb.checked && mgfCb && mgfCb.checked);
  const flagged = () => flagOk() && flagOn;
  const aw = AtcWindow.make(win, { key: 'trGeom', head: win.querySelector('.wn-head') });
  const esc = t => String(t ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  const pad = n => String(n).padStart(2, '0');
  const hhmm = t => { const d = new Date(t * 1000); return pad(d.getUTCHours()) + ':' + pad(d.getUTCMinutes()); };
  const dayKey = t => new Date(t * 1000).toISOString().slice(0, 10);
  const dayTxt = t => { const d = new Date(t * 1000); return pad(d.getUTCDate()) + '.' + pad(d.getUTCMonth() + 1) + '.'; };
  const hasAc = icao => typeof window.radarHasAircraft === 'function' && window.radarHasAircraft(icao);

  function markButtons() {
    win.querySelectorAll('[data-kind]').forEach(b => b.classList.toggle('on', b.dataset.kind === kind));
    win.querySelectorAll('[data-hours]').forEach(b => b.classList.toggle('on', +b.dataset.hours === hours));
    win.querySelectorAll('[data-idcol]').forEach(b => b.classList.toggle('on', b.dataset.idcol === idCol));
    if (flagSeg) { flagSeg.hidden = !flagOk(); flagBtn.classList.toggle('on', flagOn); }
  }
  let lastData = null;

  function render(d) {
    const what = (d.fl ? 'flagged ' : '') + (kind === 'arr' ? 'arrivals' : kind === 'dep' ? 'departures' : 'traffic');
    const span = hours === 24 ? '1 d' : hours + ' h';
    count.textContent = d.error ? '' : kind === 'both' ? `${d.arr} arr · ${d.dep} dep · last ${span}`
      : `${kind === 'arr' ? d.arr : d.dep} ${what} · last ${span}`;
    count.title = d.note ? d.note + ' – only the radar\'s own detection is shown' : '';
    if (d.note && !d.error) count.textContent += ' · radar only';
    if (d.fl && !d.error && kind === 'both') count.textContent += ' · flagged';
    if (d.error) { body.innerHTML = `<p class="wx-none">${esc(d.error)}</p>`; return; }
    const rows = d.rows || [];
    if (!rows.length) { body.innerHTML = `<p class="wx-none">No ${what} in the last ${span}.</p>`; return; }
    const both = kind === 'both';
    const cols = (both ? 7 : 6) + (window.Replay ? 1 : 0);
    let html = '<table class="tr-table"><thead><tr><th>UTC</th>' + (both ? '<th>A/D</th>' : '') +
               `<th>CALLSIGN</th><th>${idCol === 'icao' ? 'ICAO24' : 'REG'}</th><th>TYPE</th><th>RWY</th><th></th>` + (window.Replay ? '<th></th>' : '') + '</tr></thead><tbody>';
    let prevDay = dayKey(d.now || Date.now() / 1000);
    for (const r of rows) {
      const day = dayKey(r.t);
      if (day !== prevDay) { html += `<tr class="tr-day"><td colspan="${cols}">── ${dayTxt(r.t)} ──</td></tr>`; prevDay = day; }
      const ga = r.ga ? (r.ga > 1 ? 'GA' + r.ga : 'GA') : '';
      const tag = [r.callsign || r.icao, hhmm(r.t), r.kind === 'arr' ? 'ARR' : 'DEP', r.rwy || '', ga].filter(Boolean).join(' ');
      const key = r.icao + '|' + r.t;
      html += `<tr data-icao="${esc(r.icao)}" data-t="${r.t}" data-tag="${esc(tag)}"${key === selKey ? ' class="sel"' : ''} title="${esc(r.icao)}${r.ga ? ' · ' + r.ga + ' go-around' + (r.ga > 1 ? 's' : '') + ' before landing' : ''}${r.own ? ' · detected by the radar' : ''}">` +
              `<td>${hhmm(r.t)}</td>` + (both ? `<td>${r.kind === 'arr' ? 'ARR' : 'DEP'}</td>` : '') +
              `<td class="tr-cs">${esc(r.callsign || r.icao)}</td><td>${esc(idCol === 'icao' ? r.icao : (r.reg || ''))}</td><td>${esc(r.type || '')}</td>` +
              `<td>${esc(r.rwy || '---')}</td><td class="tr-ga">${ga}</td>` +
              (window.Replay ? `<td class="tr-rp" data-kind="${r.kind}" title="Replay from ${r.kind === 'arr' ? '5' : '2'} min before">▶</td>` : '') + '</tr>';
    }
    body.innerHTML = html + '</tbody></table>';
    markLive();
  }

  // rows of aircraft on the scope now are marked; the row whose track is shown is highlighted
  const HINT = / · click: (show on the scope|show the track)$/;
  function markLive(check) {
    const shown = typeof window.radarTrackShown === 'function' ? window.radarTrackShown() : null;
    if (check && selKey && shown !== selKey.split('|')[0]) selKey = null;   // removed on the scope (Esc, click)
    body.querySelectorAll('tr[data-icao]').forEach(tr => {
      const live = hasAc(tr.dataset.icao);
      tr.classList.toggle('live', live);
      tr.classList.toggle('sel', tr.dataset.icao + '|' + tr.dataset.t === selKey);
      const cs = tr.querySelector('.tr-cs');
      if (cs && window.radarMarkCs) window.radarMarkCs(cs, tr.dataset.icao);
      tr.title = tr.title.replace(HINT, '') + (live ? ' · click: show on the scope' : ' · click: show the track');
    });
  }
  let selKey = null, noteTimer = null;
  function note(txt) {
    const old = count.dataset.keep ?? count.textContent;
    count.dataset.keep = old; count.textContent = txt;
    clearTimeout(noteTimer);
    noteTimer = setTimeout(() => { count.textContent = count.dataset.keep; delete count.dataset.keep; }, 4000);
  }
  body.addEventListener('click', async e => {
    const rp = e.target.closest('.tr-rp');
    if (rp && window.Replay) {                         // ▶: replay that landing / departure
      const tr = rp.closest('tr[data-icao]');
      window.Replay.start(+tr.dataset.t - (rp.dataset.kind === 'arr' ? 300 : 120),
                          { sel: tr.dataset.icao, center: [window.RADAR_CENTER.lat, window.RADAR_CENTER.lon], range: 20, play: true });
      return;
    }
    const tr = e.target.closest('tr[data-icao]');
    if (!tr || typeof window.radarShowTrack !== 'function') return;
    const key = tr.dataset.icao + '|' + tr.dataset.t;
    if (key === selKey) { selKey = null; window.radarClearTrack(); markLive(); return; }   // second click: off
    selKey = key; markLive();
    const n = await window.radarShowTrack(tr.dataset.icao, +tr.dataset.t, tr.dataset.tag);
    if (selKey !== key) return;
    if (!n) { selKey = null; markLive(); note('No track recorded for that flight (tracks are kept for 24 h).'); }
  });

  async function load() {
    if (!on) return;
    const my = ++seq;
    try {
      const r = await fetch(`/api/efhk_traffic?kind=${kind}&hours=${hours}${flagged() ? '&f=1' : ''}`, { cache: 'no-store' });
      const d = await r.json();
      if (my === seq) { delete count.dataset.keep; lastData = d; render(d); }
    } catch (_) {
      if (my === seq) { count.textContent = ''; body.innerHTML = '<p class="wx-none">Radar server not reachable.</p>'; }
    }
  }

  win.querySelectorAll('[data-kind]').forEach(b => b.addEventListener('click', () => {
    kind = b.dataset.kind; ls('trKind', kind); markButtons(); body.textContent = 'Loading…'; load();
  }));
  win.querySelectorAll('[data-idcol]').forEach(b => b.addEventListener('click', () => {
    idCol = b.dataset.idcol; ls('trIdCol', idCol); markButtons(); if (lastData) render(lastData);
  }));
  win.querySelectorAll('[data-hours]').forEach(b => b.addEventListener('click', () => {
    hours = +b.dataset.hours; ls('trHours', String(hours)); markButtons(); body.textContent = 'Loading…'; load();
  }));

  if (flagSeg) {
    flagBtn.addEventListener('click', () => { flagOn = !flagOn; ls('trFlag', flagOn ? '1' : '0'); markButtons(); body.textContent = 'Loading…'; load(); });
    [rpfCb, mgfCb].forEach(c => { if (c) c.addEventListener('change', () => {
      const was = !!(lastData && lastData.fl);
      markButtons();
      if (on && was !== flagged()) load();
    }); });
  }

  function setOn(v) {
    on = v; cb.checked = v; ls('trOn', v ? '1' : '0');
    clearInterval(timer); clearInterval(liveTimer); timer = liveTimer = null;
    if (v) {
      aw.show(); load();
      timer = setInterval(() => { if (!document.hidden) load(); }, 60000);
      liveTimer = setInterval(() => markLive(true), 2000);
    } else aw.hide();
  }
  cb.addEventListener('change', () => setOn(cb.checked));
  window.addEventListener('radar-return', () => { if (on) load(); });      // shown again after a pause (radar.js)
  document.getElementById('trClose').addEventListener('click', () => setOn(false));
  markButtons();
  setOn(on);
})();
