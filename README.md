# ADS-B Radar

A lightweight web radar display for ADS-B / MLAT traffic, written in Python (Flask) and
plain JavaScript (canvas). © Otso Laakso / OH2GAX.

```
MODE-S Wind TCP feed (127.0.0.1:31009) → Flask backend (app_beta.py) → /api/* → browser radar (radar.js)
```

## Version numbering

The version is the date of the latest git commit (Helsinki time) as `v.DDMMYYYY`, e.g.
`v.03112026`. All changes committed on the same day share one version; a commit on a new
day is a new version. It is worked out automatically when the app starts and shown in the
top-left logo; nothing has to be edited by hand.

## Features

- Polls a TCP JSON feed (connect, read one JSON list, close) every second
- Targets with callsign, squawk (7500/7600/7700 in red), altitude/FL with trend and
  selected altitude, ground speed, registration and type, speed vector and trail
- Registration / type from BaseStation.sqb, completed from aircraft_ref.db (tar1090-db)
  when the feed has none — the files MODE-S Wind keeps up to date every morning
- **What's new · Guides** at the top of the pane: the notes of the ten newest versions (`doc/whats_new.md`)
  and the PDF user guides (`doc/guides.md`, served at `/doc/<file>`; `doc/RADAR_User_Guide.pdf`) in a window
  over the scope
- **Own position**: a small triangle at a position entered in decimal degrees
- **METAR & TAF** window for any airport (EFHK by default): movable, resizable, remembered; a
  **Reports** tab with MODE-S Wind's pilot reports, WXREPs, SIGMETs / AIRMETs and windshear METARs
  (12 / 24 h, a new-report dot, ARS / AIREP positions on the scope; `static/js/reports.js`)
  and a **SNOWTAM** tab: the runway conditions of the 24 IFR aerodromes of the Helsinki FIR (RWYCC per
  third, contaminant, coverage / depth, assessment time and age, remarks; a changed-SNOWTAM dot; the
  SNOWTAM of the replay time in a replay; `snowtam.py`, `static/js/snowtam.js`)
- **Replay** of the last 30 days: play / pause, 1×–60×, jumps, UTC time entry, day chooser, a slider
  with the go-arounds, share links, ▶ in the EFHK traffic window (`static/js/replay.js`); in the app a
  replay sheet (☰ → Replay), ▶ on the EFHK traffic page, `/app?replay=…` links
- **EFHK traffic** window: landings and departures (ARR / DEP / BOTH, 1 h – 1 d) with runway and
  go-arounds, read from MODE-S Wind's database and completed with the radar's own detection;
  click a row to draw that flight's track
- **Mobile app** at `/app`: the same scope full screen with touch (drag, pinch, tap), a ☰ menu
  in ATC Gray (labels, vector / trail / history line, map lines, theme, Auto QNH), EFHK traffic and
  METAR & TAF pages, own position from the phone's GPS, Add to Home Screen; its own settings
- **Go-around alarm**: a red GA after the callsign (flashing 60 s, then steady until the landing),
  from the radar's own EFHK go-around / landing / departure detection (`movements.py`)
- **History line** of the selected aircraft: its whole current flight from the radar's own
  track recorder (`tracks.db`, 24 h), high resolution in turns and go-arounds
- Move the map by dragging it, zoom with the mouse wheel (2–400 NM); ⌂ returns to the default centre
- Aircraft updated every second (ADS-B positions decoded from the Beast feed every second); map lines loaded once and drawn from a cached background layer
- Auto QNH from the latest METAR (default EFHK) for altitudes below 5000 ft
- Label style **Classic** (the original labels) or **TopSky (ATC)**: three-line labels
  (callsign / level, trend and selected level / speed in tens of kt and type) with leader
  lines and automatic anti-overlap, as in MODE-S Wind's ATC display; the aircraft under the
  mouse or a clicked one shows the six-line extended label with IAS, TAS, Mach, magnetic
  heading, drift, roll, wind, temperature and NACp from MODE-S Wind's Beast feed
- **AIP Finland, updated automatically** (`navdata.py`): the Finnish navaids, IFR points (en-route and the
  aerodromes' own), the RNAV routes, the FIR, TMA / CTA / CTR, ACC sectors, prohibited / restricted /
  danger areas and the TSA / TRA training areas from the eAIP of AIS Finland, with the units' frequencies
  (ENR 2.1; the CTRs from the tower of AD 2.18) for MAP → Freq; a new AIRAC amendment is installed when it
  takes effect
- **Active airspace** (`airact.py`): the restricted and danger areas activated by NOTAM (firing, UAV, exercises)
  and the training areas of the daily Airspace Use Plan (AUP / UUP) in red with their limits and end time,
  checked every 30 minutes; inactive areas shown or hidden; in a replay the areas active then
- Airports (OurAirports), navaids outside Finland (OurAirports) and line overlays (coast, water, borders,
  runways); the final approach lines of every Finnish airport come from the AIP (AD 2.12 thresholds and
  bearings, AD 2.24 instrument approaches)
- Left pane in the ATC style of the windows (`templates/_side.html`, `static/js/sidepane.js`): sections that open /
  close, on / off buttons (dark = on), button rows for choices, « hides the pane
- **TRAFFIC** window: all aircraft in a movable / resizable table, sortable, a row click selects the aircraft
  (`static/js/trafficlist.js`)
- **FLIGHT SEARCH** window (`static/js/flightsearch.js`, `/api/flights`): the recorded flights (150 NM) by
  registration, ICAO24 or callsign (`*` = any, empty = all) today, on one day, in a UTC time range or all of
  the flight log (2 years), with their EFHK landing / departure; a row click draws the flight's track
  (bringing it into view; older than 30 days: the light track), ▶ replays it (30 days). In the app: ☰ → Flight search
- Four themes, label overlap avoidance, a filter by ICAO24 code / range, registration or callsign (`*` = any), Solo (only the selected aircraft)
- "FEED LOST" warning when the feed stops; targets are cleared after 30 s
- All viewer settings are kept in the browser (localStorage); "Reset UI" clears them. A new browser starts with
  the defaults of `static/js/defaults.js` (only settings not chosen yet are filled in; the app has its own)
- STATUS → DATA (`static/js/datastatus.js`, `/api/data_status`): what the server has downloaded and when it checks next; the flight log; the registration databases (BaseStation.sqb / aircraft_ref.db: aircraft, MODE-S Wind's last successful update from aircraft_ref.db's `meta` table — `ok_ts`, `last_ok`, `last_run`); a failed or old source also warns on the scope (`DATA: …`)

## Data and credits

- Traffic: the MODE-S Wind receiver in Tuusula (ADS-B, MLAT, Mode S / Comm-B).
- **AIP Finland** (eAIP), the **NAV WRNG** pre-flight information bulletin (NOTAM), the **AD 2 aerodromes (IFR)**
  bulletin (SNOWTAM) and the **Airspace Use Plan** AUP / UUP: AIS Finland, Fintraffic Air Navigation Services, https://www.ais.fi. AIP Finland GEN 0.1:
  *aeronautical data is available for further refining and research without a separate fee or agreement*
  (resale excluded). Shown for information only, not for navigation.
- METAR and TAF: NOAA / National Weather Service (tgftp.nws.noaa.gov).
- Pilot reports, WXREPs, SIGMETs: the Finnish aviation weather service, collected by MODE-S Wind.
- Airports and navaids outside Finland: OurAirports (public domain). State borders: Natural Earth (public domain).

The same text is in the ABOUT tab of the What's new window (`doc/about.md`).

## Running on the AWS server

The app runs as the systemd service `adsb-radar` on 127.0.0.1:5300 behind nginx, from `/home/ubuntu/adsb_radar`. See `deploy/adsb-radar.service`.

### Updating from GitHub — `update.sh`

Nothing updates automatically. After pushing to GitHub, log in to the server and run:

```bash
cd ~/adsb_radar
bash update.sh            # shows the new commits and asks: Update? [y/N]
bash update.sh --check    # only show what is new, change nothing
bash update.sh --status   # running version and service state
bash update.sh --yes      # update without asking
bash update.sh --force    # reinstall packages + restart even if nothing is new
```

An update: `git fetch` → reset to `origin/main` → `pip install` if requirements.txt changed
→ Python syntax check → restart service → health check. If the new version does not start,
it rolls back to the previous commit by itself. Hand edits made on the server are saved to
`.update_state/*.patch` before being replaced — make changes in the repository instead.

### Development workflow

1. Edit and test locally (`bash adsb_radar_ui/run_beta.sh`, or `python app_beta.py`)
2. Add a short user-oriented note to `doc/whats_new.md` under `## v.DDMMYYYY — title`
   (one section per day; newest first) — it appears in the What's new window
3. Commit and push to `main`
4. On the server: `cd ~/adsb_radar && bash update.sh`, answer `y`; the logo shows the new version

## Configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `ADSB_TCP_HOST` / `ADSB_TCP_PORT` | 127.0.0.1 / 31009 | JSON feed |
| `HOST` / `PORT` | 127.0.0.1 / 5300 | web server address |
| `POLL_SECONDS` | 1 | feed poll interval (the browser asks every second too) |
| `CENTER_LAT` / `CENTER_LON` | 60.3172 / 24.9633 | default radar center (EFHK) |
| `REG_DB_PATH` | `~/mode_s_wind/data/BaseStation.sqb` | registration database (read-only) |
| `REF_DB_PATH` | `~/mode_s_wind/data/aircraft_ref.db` | tar1090-db reference data; empty = off |
| `MSW_DB_PATH` | `~/mode_s_wind/data/modes_meteo.db` | MODE-S Wind's database for the EFHK traffic window (read-only) |
| `METAR_STATION` | EFHK | Auto QNH station |
| `METAR_URL` | NOAA tgftp `{icao}.TXT` | METAR source (same as MODE-S Wind) |
| `TAF_URL` | NOAA tgftp `forecasts/taf/stations/{icao}.TXT` | TAF source (same as MODE-S Wind) |
| `BEAST_HOST` / `BEAST_PORT` | 127.0.0.1 / 31005 | MODE-S Wind's Beast feed for the extended label; `0` = off |
| `TRACKS_DB_PATH` | `adsb_radar_ui/data/tracks.db` | the radar's own track recorder (created automatically, not in git) |
| `TRACKS_HOURS` | 24 | how long tracks are kept |
| `REPLAY_DIR` | `adsb_radar_ui/data/replay` | the replay recorder's day files (created automatically, not in git) |
| `REPLAY_DAYS` / `REPLAY_RANGE_NM` | 30 / 150 | days kept / aircraft within this range of the centre |
| `REPLAY_MIN_FREE_GB` | 5 | recording pauses below this much free disk |
| `NAVDATA_AUTO` / `NAVDATA_CHECK_HOURS` | 1 / 24 | check the AIP of Finland for a new AIRAC amendment (`0` = off) / how often |
| `NAVDATA_RETRY_MIN` | 60 | after a failed AIP check, try again in this many minutes |
| `FLIGHTLOG_DIR` / `FLIGHTLOG_DAYS` | data/flightlog / 731 | the flight log of the flight search and how many days it keeps |
| `REGDB_MAX_AGE_DAYS` | 3 | STATUS → DATA / the scope warn when MODE-S Wind's registration databases have not been updated for this long |
| `NAVDATA_DIR` | `adsb_radar_ui/data/navdata` | the installed AIP data (created automatically, not in git) |
| `AIRACT_AUTO` / `AIRACT_CHECK_MIN` | 1 / 30 | check the active areas (NOTAM, AUP / UUP; `0` = off) / how often, minutes |
| `SNOWTAM_AUTO` / `SNOWTAM_CHECK_MIN` / `SNOWTAM_KEEP_DAYS` | 1 / 30 / 31 | check the SNOWTAMs (`0` = off) / how often, minutes / how long the changes are kept for the replay |
| `AIRACT_DIR` / `AIRACT_KEEP_DAYS` | `adsb_radar_ui/data/airact` / 31 | the kept results of the checks (for the replay; not in git) / days kept |
| `MAG_DECLINATION` | 10.5 | used for the wind only if `pygeomag` (WMM2025) is missing |
| `FEED_STALE_SECONDS` | 30 | feed silence before targets are cleared |
| `MAX_RANGE_NM` | 0 | drop targets beyond this range (0 = off) |
| `DEBUG_API` | 0 | `1` enables `/api/debug/reg?hex=…` and `/api/debug/schema` |

Databases are opened read-only and never created; a changed or replaced file is noticed
within 30 s. If `~/mode_s_wind/data` does not exist, `adsb_radar_ui/data/BaseStation.sqb` is used.

## TopSky extended label and the Beast feed

`ehs.py` reads MODE-S Wind's local Beast feed (switch on *Beast feed* on MODE-S Wind's
Maintenance page; it listens on 127.0.0.1:31005 unless its config says otherwise) and
decodes, with pyModeS like MODE-S Wind, only the replies of the aircraft on the radar:
Comm-B BDS 5,0 / 6,0 / 4,0 and ADS-B types 29 / 31. The wind comes from a BDS 5,0 + 6,0
pair (wings level), the temperature from TAS and Mach, both averaged over a minute —
the same method as MODE-S Wind. Without the Beast feed the radar works as before and the
extended label shows `---` for the Comm-B values.

It also decodes the ADS-B airborne / surface positions (types 5–18, 20–22) and velocities
(type 19) of those aircraft, locally against a known reference position, and checks each
one against the JSON feed (within 20 NM) and the previous position (under 900 kt). A fresh
ADS-B position (under 3 s old) replaces the JSON feed's position in `/api/aircraft`
(`pos_src: "adsb"`), so ADS-B aircraft move every second although the JSON feed is
refreshed every 2 s.

## Track recorder (history line)

`tracks.py` stores the positions of every aircraft in `tracks.db` (SQLite, WAL) for
`TRACKS_HOURS`: the ADS-B positions above, and the JSON feed's positions of aircraft
without ADS-B (MLAT). To keep the file small without losing shape, a point is kept when the
direction changes by 1.5° or more, the altitude by 50 ft or more, or else every 5 s (once a
minute when standing still) — about 85 bytes a point, 6–8 MB per 100 aircraft-hours, so a
busy day around EFHK is some tens of MB. A flight ends after
20 minutes without positions. The file is written every 3 s and cleaned every hour.

## Replay recorder (`replay.py`)

Every second, every aircraft within `REPLAY_RANGE_NM` (150) of the centre: position, altitude, ground
speed, track, vertical rate and position source, the label values (callsign, squawk, selected
altitude, registration, type) and the extended label's Comm-B values when they change, plus the
EFHK movements and the METARs. One SQLite file per UTC day in `REPLAY_DIR`
(`adsb_radar_ui/data/replay/YYYY-MM-DD.db`, not in git, untouched by `update.sh`), one row per
aircraft per minute: delta-coded integers, zlib-compressed (about 5 bytes per aircraft-second, 9 with
Comm-B, in tests). The minute in memory is written when it ends; older days than `REPLAY_DAYS` (30)
are deleted hourly; writing pauses while the disk has less than `REPLAY_MIN_FREE_GB` (5) free.
`/api/ehs_status` → `replay` shows the size, bytes per sample and errors.

Each day file also has a **flight index** (table `flights`: one row per aircraft and callsign while it is seen
with gaps of at most 10 minutes — ICAO24, callsign, registration, type, first / last minute, first / last
position), written with the blocks. Files recorded before the index existed get it once, in the
background after a start (newest day first, from their blocks; `/api/ehs_status` → `replay` →
`flight_index`). The FLIGHT SEARCH reads it (`/api/flights`), joining a flight split by midnight or a
restart.

The replay screen (`static/js/replay.js`, desktop): the bar and the banner are built by the script;
it fetches 5-minute chunks (`/api/replay/chunk`, step 1–10 s by the speed, the next one in advance),
interpolates the positions between samples and hands them to `radar.js` through `ingestAircraft()`
— the same path as the live feed, so labels, trails, the GA mark and TopSky work unchanged.
`radarNow()` is the replay clock while a replay runs (`window.Replay.active`); the live poll stops
until *LIVE*. The history line comes from `/api/replay/track/<hex>?t=` and is drawn up to the
replay time, the extended label from the chunk's Comm-B values, the QNH from the chunk's METAR.
A link `/?replay=2026-11-05T14:40:00Z&speed=10&c=lat,lon&r=20&sel=hex` opens a replay. The
replay endpoints are public and rate-limited per IP (`REPLAY_REQ_PER_MIN` 240); finished chunks are
kept in memory (80) and cached by the browser for a day. The app has no replay screen yet.

## Flight log (`flightlog.py`)

The flight search keeps longer than the replay: every flight of the replay recording is copied into
`FLIGHTLOG_DIR` (`adsb_radar_ui/data/flightlog/flightlog.db`, not in git, untouched by `update.sh`) and
kept `FLIGHTLOG_DAYS` (731) days, while the replay itself keeps 30. One row per flight: ICAO24, callsign,
registration (also without the dash), type, first / last second and position, the EFHK landings /
departures and a **light track** (one point every 30 s, delta-coded and zlib-compressed). About 850
flights a day here, roughly 250–300 MB for two years. A background job copies each finished UTC day once
(at the start and every hour, oldest first; a flight over midnight is joined to its row of the day
before) and deletes the rows older than the kept days once a day. This file is the only copy of the
flights older than 30 days: include it in backups.

`/api/flights` reads the log for the copied days and the replay day files for the rest (today), joins
the parts of one flight and marks the flights whose replay still exists (`replay`). Limits (server): an
empty search at most 31 days; a search over 31 days needs at least 3 characters besides `*` in each word;
at most 10 words and 500 rows; a search over 31 days counts as 10 requests in the per-IP limit.
`_old_flights_ok()` in `app_beta.py` decides who may read flights older than the replay (now everyone):
the place for a login later.

## Mobile app (`/app`)

`templates/app.html`, `static/js/app.js`, `static/css/app.css`. The scope is the desktop one
(`radar.js` / `topsky.js`): the desktop sidebar (`templates/_side.html`, shared by both pages) is
included hidden, `radar.js` reads and drives its controls, and the app's menu sets them — so a fix
or feature of the scope is in both. The desktop pane draws the same controls as buttons: every on / off is a hidden check box inside
`<label class="tg">` (inverted with `:has(input:checked)`), every choice a hidden `<select>` shown by
`sidepane.js` as `<span class="seg" data-for="id">` — the ids, the change events and the localStorage
keys are the same as before. The app's settings are kept apart: on `/app` every localStorage
key is stored as `m.<key>` (phone defaults on the first start: TopSky, 20 NM, history line on,
coastline / water / airport / FIR lines). Touch: pointer events on the canvas (one finger moves,
two pinch-zoom around the fingers); `RADAR_HIT_PX = 24` (finger), `RADAR_NO_HOVER` (no hover
labels), `RADAR_OWN_SCALE = 2` (the GPS position marker). `◎` uses the Geolocation API (HTTPS),
*Keep the screen on* the Screen Wake Lock API. `/app.webmanifest` and `static/icons/` for
Add to Home Screen. The desktop page has a *Mobile version* link; there is no redirect.

## EFHK movements (go-around alarm)

`movements.py` follows every aircraft within 30 NM of EFHK below 5000 ft on each update
(once a second), with altitudes corrected to MSL by the QNH of the latest EFHK METAR. It
uses MODE-S Wind's go-around rules (collector/windshear.py), timed in seconds:

- **approach** — in a runway's ILS corridor (±2.5 NM, 0–25 NM out, track within 60°, not
  more than 1000 ft below the 3° path) and descending for 10 s;
- **go-around** — on an approach, climbing ≥ 600 fpm below 2200 ft for 4 s and 50 ft; or,
  after crossing the threshold, 200 ft above the height there (low go-around, touch-and-go);
- **landing** — the threshold crossed and no climb for 60 s (or under 80 kt), or lost on
  short final (within 4 NM, below 1500 ft);
- **departure** — within 6 NM below 1500 ft, climbing ≥ 300 fpm at ≥ 90 kt, not on an
  approach or after a go-around; runway from the direction and the extended centreline.

A go-around puts `ga: {age, n, rwy}` on the aircraft in `/api/aircraft` (the GA mark) until
the landing, at most 30 min. The events are stored in `tracks.db` (table `movements`, 24 h);
the EFHK traffic window adds the landings and departures that MODE-S Wind has no row for
(same aircraft and kind within 10 minutes, `own: true`). Without MODE-S Wind's database
the window shows the radar's own rows only.

## AIP Finland (`navdata.py`)

The Finnish navaids, IFR points, routes and airspaces come from the eAIP of AIS Finland (Fintraffic ANS,
`https://www.ais.fi/eaip/`). AIP Finland GEN 0.1: *aeronautical data is available for further refining and
research without a separate fee or agreement* (resale excluded). Shown for information only, not for
navigation. A thread of the radar checks once a day (first 60 s after the start) which package is in force
(the list at `/eaip/`, by effective date); only when it differs from the installed one it downloads ENR 2.1,
ENR 3.2 (one page per route), ENR 4.1, ENR 4.4, ENR 5.1, ENR 5.2 and, for each aerodrome, AD 2 page 1 (AD 2.17 CTR,
AD 2.19 navaids) and the WAYPOINTS AND FIXES PDF (read with `pypdf`) — about 80 requests, 20 s. The result is
checked (counts within limits, positions inside Finland, shapes) before it replaces the previous data;
on any failure the old data stay and `/api/navaids_meta` → `navdata.error` says why. Limits that run "along
the state border" follow `data/fi_borders.geojson` (Finland's land borders, Natural Earth, public domain).

Files in `data/navdata/` (not in git): `AIRAC.json` (package, effective date, AMDT, counts, time),
`points.csv`, `navaids.csv`, `overlays/fi_fir|fi_tma|fi_sectors|fi_restricted|fi_tsa|fi_routes|fi_approach.geojson`
(fi_tsa: the TSA / TRA / CBA training areas of ENR 5.2, without the flight plan buffer zones ...Z)
(fi_approach: every runway end with an instrument approach chart in AD 2.24 — ILS, LOC, RNP, VOR, NDB — from
its AD 2.12 threshold, against the true bearing, 0–5, 6–10 and 11–15 NM, as MODE-S Wind's ATC map). The radar
reads them again after an update (no restart); the layer URLs carry the package, so browsers fetch the new
lines. `/api/airspace_labels` gives the LIMITS labels (name, class, upper / lower limit and the point of each
TMA / CTA / CTR, sector and P / R / D area farthest from its edges — polylabel, with the smaller areas inside
it as holes — and how many NM are free around it); radar.js draws a label only when the area is big enough on
the screen and not over another label. Inside the Finnish FIR the navaids come only from the AIP; outside it
from `data/navaids.csv`. By hand:
`venv/bin/python navdata.py` (update if needed), `--force` (rebuild now), `--status`.

## Active airspace (`airact.py`)

Every 30 minutes (first 75 s after the start) a thread of the radar reads two open sources of AIS Finland:
the **NAV WRNG** bulletin of the Helsinki FIR (`https://www.ais.fi/bulletins/wrng.htm`: the NOTAMs that
activate restricted and danger areas; an activation is a NOTAM with an area designator and `ACT`, its FROM /
TO and SCHEDULE — `0700-1800`, `MON-FRI 0600-1500 EXC DEC 24 25`, `04 0400-1355, 05-06 0400-1800`,
`OCT 29 1000-1700` … — become time windows; a temporary area given as `PSN … RADIUS …` gets a circle) and the
**AUP / UUP** (`https://www.ais.fi/aup/index.html`, PDF read with `pypdf`, valid 0600–0600 UTC; a UUP replaces
the AUP of the day): the AMC Manageable Areas with levels and times, the buffer zones (…Z) left out. Every result
that differs from the one before is kept in `data/airact/airact.db` (31 days), so `active_at(t)` — and a replay —
gives the areas active at any moment. `/api/airspace_active?t=` (default now, cached per minute). The overlay
API sends the area of each line (`ids`), so radar.js draws the active ones in red with a tag
(`EFR92A / SFC–FL310 →1400Z`) and the others as the Lines buttons say, or hides them (MAP → Inactive HIDE).
By hand: `venv/bin/python airact.py` (check now), `--status`.

## Feed format

A TCP server that sends one JSON array of aircraft per connection and closes it:

```json
[{"hex": "461E1A", "fli": "FIN7LH", "lat": 60.317, "lon": 24.963, "alt": 36000,
  "spd": 450, "trk": 180, "vrt": 0, "squ": "2034", "alts": 36000, "typ": "A321", "reg": "OH-LZA"}]
```

`alts` is the selected (MCP) altitude in feet. `reg` and `typ` are optional.

## API

| Endpoint | Returns |
|---|---|
| `/api/replay/range` | the replay recorder's days, first / last recorded second |
| `/api/replay/chunk?t=&min=1..10&step=1\|2\|5\|10` | all recorded aircraft for 1–10 minutes from `t` (samples, labels, Comm-B with `decl`, events, METAR) |
| `/api/replay/track/<hex>?t=` | recorded history line around time `t` (3 h before, 1 h after); with `&t0=&t1=` exactly that span (at most 12 h) |
| `/api/flights?q=&from=&to=` | flight search: recorded flights between `from` and `to` (epoch) matching `q` (ICAO24, ranges, registrations, callsigns, `*`; empty = all, at most 31 days), newest first, at most 500, with their EFHK movements; `replay` = the replay exists, `id` / `trk` = a light track in the flight log; `pending` = days still being indexed |
| `/api/flights/range` | what the flight search covers: the oldest flight, the days kept by the replay and the flight log |
| `/api/flights/track/<id>` | the light track of a flight in the flight log (one point every 30 s) |
| `/api/replay/events?t0=&t1=` | recorded go-arounds, landings and departures (at most 2 days) |
| `/api/wx/reports` | MODE-S Wind's pilot reports (24 h) and METARs with windshear, cached 60 s |
| `/api/snowtam?icao=&t=` | the SNOWTAM of an IFR aerodrome of the Helsinki FIR in force now, or at `t` (a replay): runways with RWYCC, coverage, depth, contaminant, assessment time; remarks; the message |
| `/app`, `/app.webmanifest` | the mobile app and its web-app manifest |
| `/api/aircraft` | targets, `feed_age`, `error`, `feed_lost`, `version` |
| `/api/navaids?clat=&clon=&nmr=` | airports / navaids / waypoints within `nmr` NM |
| `/api/navaids_meta` | counts, sources and `navdata` (AIRAC package, effective date, last check, error) |
| `/api/airspace_labels` | the LIMITS labels of the AIP airspaces (name, class, upper / lower, position, free radius) |
| `/api/airspace_active?t=` | the areas active at `t` (default now): id, source, limits, until; temporary circles; last check |
| `/api/data_status` | the downloads: AIP (AIRAC in use, last / next check, next AIRAC), NOTAM and AUP / UUP (last / next check, last change, count, error) — STATUS → DATA |
| `/api/overlays_meta`, `/api/overlay/<name>?dec=2` | line overlays (GeoJSON in `data/overlays`), one whole layer, gzip, cacheable |
| `/api/qnh` | latest METAR and QNH (Auto QNH, `METAR_STATION`) |
| `/api/efhk_traffic?kind=both&hours=3` | EFHK landings / departures from MODE-S Wind (kind arr/dep/both, hours 1/3/6/12/24) |
| `/api/wx?icao=EFHK` | METAR and TAF of one airport (cached 10 min, shared by all viewers) |
| `/api/whatsnew` | the ten newest versions of `doc/whats_new.md`, the user guides of `doc/guides.md`, the ABOUT text of `doc/about.md` |
| `/doc/<file>` | a user guide PDF listed in `doc/guides.md` (nothing else), no-cache |
| `/api/ac/<hex>` | Comm-B / EHS values of one aircraft (TopSky extended label) |
| `/api/track/<hex>?t=&since=` | history line: the points `[t, lat, lon, alt, src]` of the flight around time `t` (default the latest), only newer than `since` |
| `/api/ehs_status` | Beast feed reader: connected, messages, ADS-B positions, aircraft with Comm-B; `tracks`: recorder status; `movements`: QNH, GA marks, recent events |

## Folders

- `adsb_radar_ui/` – the application (Flask app, static files, data)
- `deploy/` – reference systemd unit
- `LICENSE` – GNU GPL v3
- `doc/` – `whats_new.md`, the notes of the What's new window; `guides.md` and the user guide PDFs; `about.md` (ABOUT tab)
- `tmp_files/` – local scratch folder, not in git

## License

Copyright © 2026 Otso Laakso (OH2GAX)

This project is licensed under the **GNU General Public License v3.0**. You are free to use, study, modify and distribute this software under the terms of the GPLv3. Any derivative work must also be distributed under the same license.

See the [LICENSE](LICENSE) file for the full license text, or visit [https://www.gnu.org/licenses/gpl-3.0.html](https://www.gnu.org/licenses/gpl-3.0.html).

The project uses several open-source libraries (Flask, pyModeS, pygeomag, pypdf) which retain their own respective licenses. The data it shows stay under the terms of their providers — see the *Data and credits* section.

### Credit and commercial use

ADS-B Radar is free software: you may use it — also commercially — under the terms of the GPLv3. If you build on it, for example as the base of a product, a service, a publication or a research project, a mention of the original project and its author is much appreciated, for example in the documentation, the "About" page or the credits:

> Based on ADS-B Radar (adsb_radar) by Otso Laakso (OH2GAX) — https://github.com/oh2gax/adsb_radar

A short note to the author (a GitHub issue is fine) is also welcome — it is always nice to hear where the work is being used.

When you distribute the software or a work based on it, the GPLv3 itself requires, in short (the [LICENSE](LICENSE) text is what counts):

- keeping the copyright notice above and the license notices intact;
- marking your changes, with a date;
- releasing the whole work under the GPLv3 and giving its recipients the source code — so a closed-source (proprietary) product cannot include this code.

If you are interested in other licensing terms, please contact the author via GitHub.
