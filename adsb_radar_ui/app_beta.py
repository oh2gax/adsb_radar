
import os, re, time, threading, csv, sys, json, socket, subprocess, sqlite3, urllib.request
from datetime import datetime
from math import radians, cos, sin
from urllib.request import pathname2url
from flask import Flask, jsonify, render_template, request, abort, Response, send_from_directory
import gzip
from overlays import register_overlays
import config
import ehs
import tracks
import movements
import replay
import flightlog
import snowtam
import navdata
import rpf
import airact

app = Flask(__name__, static_url_path="/static")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _compute_version():
    """Version = date of the latest git commit in Helsinki time, e.g. v.03112026.
    Returns (version, asset_tag); asset_tag (commit hash) busts browser caches after updates."""
    def git(*args):
        try:
            r = subprocess.run(["git", *args], cwd=BASE_DIR, capture_output=True, text=True, timeout=5)
            return r.stdout.strip() if r.returncode == 0 else ""
        except Exception:
            return ""
    ts, short = git("log", "-1", "--format=%ct"), git("log", "-1", "--format=%h")
    if ts.isdigit():
        try:
            from zoneinfo import ZoneInfo
            dt = datetime.fromtimestamp(int(ts), ZoneInfo("Europe/Helsinki"))
        except Exception:
            dt = datetime.fromtimestamp(int(ts))
        return "v." + dt.strftime("%d%m%Y"), short or ts
    return "v.dev", str(int(time.time()))


APP_VERSION, ASSET_TAG = _compute_version()
print(f"[app] adsb_radar {APP_VERSION} ({ASSET_TAG})", flush=True)

# data = last good result, ok_ts = time of last successful feed read, err = last error
_cache = {"ts": 0, "ok_ts": 0, "data": None, "err": None}

def _nm_distance(lat1, lon1, lat2, lon2):
    from math import radians, sin, cos, atan2, sqrt
    dlat = radians(lat2 - lat1)
    dlon = radians(lon2 - lon1)
    a = sin(dlat/2)**2 + cos(radians(lat1))*cos(radians(lat2))*sin(dlon/2)**2
    c = 2 * atan2(sqrt(a), sqrt(1-a))
    km = 6371.0 * c
    return km * 0.539957

def _within_range(obj):
    if not config.MAX_RANGE_NM or not isinstance(obj, dict):
        return True
    try:
        lat = obj.get("lat") or obj.get("latitude")
        lon = obj.get("lon") or obj.get("longitude")
        if lat is None or lon is None:
            return True
        return _nm_distance(config.CENTER_LAT, config.CENTER_LON, float(lat), float(lon)) <= config.MAX_RANGE_NM
    except Exception:
        return True

# --- Registration / type lookup ---
# 1. BaseStation.sqb (table Aircraft) - on AWS the copy that mode_s_wind completes every morning
# 2. aircraft_ref.db (table ac, ~620 000 aircraft from tar1090-db, also from mode_s_wind)
#    fills whatever BaseStation.sqb does not have.
# Both are opened read-only and never created. Results are cached with an expiry, and the cache
# is cleared when either file changes, so daily updates show up without restarting this service.
REG_DB_PATH  = config.REG_DB_PATH
REF_DB_PATH  = config.REF_DB_PATH
REG_TABLE    = os.environ.get("REG_TABLE")      # optional override
REG_ICAO_COL = os.environ.get("REG_ICAO_COL")   # optional override
REG_REG_COL  = os.environ.get("REG_REG_COL")    # optional override
REG_TYPE_COL = os.environ.get("REG_TYPE_COL")   # optional override
REG_HIT_TTL  = 6 * 3600    # seconds a found registration/type is cached
REG_MISS_TTL = 10 * 60     # seconds a "not found" result is cached
REG_CACHE_MAX = 20000

_reg_lock = threading.Lock()
_meta_cache = {}   # HEX -> (expires_ts, reg, type)
_schema = {"table": None, "icao_col": None, "reg_col": None, "type_col": None, "source": None}
_reg_state = {"next_detect": 0.0, "next_check": 0.0, "last_msg": {}}


def _reg_log(msg, key="regdb"):
    """Print a message only when it differs from the previous one with the same key (no log spam)."""
    if _reg_state["last_msg"].get(key) != msg:
        _reg_state["last_msg"][key] = msg
        print(msg, flush=True)


def _reg_reset_schema():
    _schema.update({"table": None, "icao_col": None, "reg_col": None, "type_col": None, "source": None})
    _reg_state["next_detect"] = 0.0


class _ReadOnlyDb:
    """A SQLite file opened read-only. The file is checked at most every 30 s: a missing file is
    never created, a replaced file is reopened, and a changed file sets `changed` (cache reset)."""

    def __init__(self, name, path):
        self.name, self.path = name, path
        self.conn, self.ident, self.mtime = None, None, None
        self.next_stat = 0.0
        self.changed = False

    def get(self):
        if not self.path:
            return None
        now = time.time()
        if now < self.next_stat:
            return self.conn
        self.next_stat = now + 30
        try:
            st = os.stat(self.path)
        except OSError:
            if self.conn is not None:
                self._close()
                self.changed = True
            _reg_log(f"[regdb] {self.name} not found: {self.path}", self.name)
            return None
        ident = (st.st_dev, st.st_ino)
        if self.conn is not None and ident == self.ident:
            if st.st_mtime != self.mtime:
                self.mtime = st.st_mtime
                self.changed = True
            return self.conn
        self._close()
        try:
            uri = "file:" + pathname2url(os.path.abspath(self.path)) + "?mode=ro"
            self.conn = sqlite3.connect(uri, uri=True, check_same_thread=False, timeout=2.0)
            self.ident, self.mtime, self.changed = ident, st.st_mtime, True
            _reg_log(f"[regdb] {self.name} opened read-only: {self.path}", self.name)
        except Exception as e:
            self.conn = None
            _reg_log(f"[regdb] {self.name} cannot be opened ({self.path}): {e}", self.name)
        return self.conn

    def _close(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
        self.conn, self.ident, self.mtime = None, None, None


_bs_db = _ReadOnlyDb("BaseStation.sqb", REG_DB_PATH)
_ref_db = _ReadOnlyDb("aircraft_ref.db", REF_DB_PATH)


REGDB_MAX_AGE_DAYS = float(os.environ.get("REGDB_MAX_AGE_DAYS", "3"))
_regdb_st = {"t": 0.0, "v": None, "bs_n": (None, None)}


def _regdb_status():
    """For STATUS -> DATA: BaseStation.sqb (aircraft) and aircraft_ref.db (aircraft, MODE-S Wind's last
    successful update: meta ok_ts / last_ok / last_run), checked at most once a minute. error: a file
    missing or unreadable, or MODE-S Wind's last update failed; old: no successful update for
    REGDB_MAX_AGE_DAYS days."""
    now = time.time()
    if _regdb_st["v"] is not None and now - _regdb_st["t"] < 60:
        return _regdb_st["v"]
    out = {"bs_n": None, "ref_n": None, "ok_ts": None, "error": None, "old": False, "update_failed": False,
           "max_age_days": REGDB_MAX_AGE_DAYS}
    errs = []
    with _reg_lock:
        conn = _reg_connect()
        ref = _ref_db.conn
        if REG_DB_PATH:
            if conn is None:
                errs.append("BaseStation.sqb " + ("cannot be opened" if os.path.exists(REG_DB_PATH) else "not found"))
            else:
                try:
                    key = _bs_db.mtime
                    if _regdb_st["bs_n"][0] != key:
                        _regdb_st["bs_n"] = (key, conn.execute("SELECT COUNT(*) FROM Aircraft").fetchone()[0])
                    out["bs_n"] = _regdb_st["bs_n"][1]
                except Exception as e:
                    errs.append(f"BaseStation.sqb: {e}")
        if REF_DB_PATH:
            if ref is None:
                errs.append("aircraft_ref.db " + ("cannot be opened" if os.path.exists(REF_DB_PATH) else "not found"))
            else:
                try:
                    try:
                        meta = dict(ref.execute("SELECT key, value FROM meta").fetchall())
                    except sqlite3.Error:
                        meta = {}
                    n = meta.get("ac_entries")
                    out["ref_n"] = int(n) if n else ref.execute("SELECT COUNT(*) FROM ac").fetchone()[0]
                    out["ok_ts"] = float(meta.get("ok_ts") or 0) or _ref_db.mtime
                    if meta.get("last_ok") == "0":
                        try:
                            last = json.loads(meta.get("last_run") or "{}")
                        except ValueError:
                            last = {}
                        out["update_failed"] = True
                        errs.append("MODE-S Wind: " + ("; ".join(last.get("errors") or [])[:160] or "the last update failed"))
                except Exception as e:
                    errs.append(f"aircraft_ref.db: {e}")
    if out["ok_ts"] and now - out["ok_ts"] > REGDB_MAX_AGE_DAYS * 86400:
        out["old"] = True
    out["error"] = "; ".join(errs)[:300] or None
    _regdb_st.update(t=now, v=out)
    return out


def _reg_connect():
    """Open/check both databases; clear the cache if either changed. Returns the BaseStation connection."""
    conn = _bs_db.get()
    _ref_db.get()
    if _bs_db.changed:
        _reg_reset_schema()
    if _bs_db.changed or _ref_db.changed:
        _meta_cache.clear()
        _bs_db.changed = _ref_db.changed = False
    return conn


def _ref_lookup(key):
    """(reg, type) from aircraft_ref.db table ac, or (None, None)."""
    conn = _ref_db.conn
    if conn is None:
        return None, None
    try:
        row = conn.execute("SELECT reg, type FROM ac WHERE icao = ?", (key,)).fetchone()
    except sqlite3.Error as e:
        _reg_log(f"[regdb] aircraft_ref.db lookup failed: {e}", "ref_err")
        return None, None
    if not row:
        return None, None
    return (str(row[0]).strip().upper() or None) if row[0] else None, \
           (str(row[1]).strip().upper() or None) if row[1] else None


def _detect_schema(conn):
    """Find table + ICAO, registration and type columns. Retries at most once a minute."""
    if _schema["table"] and _schema["icao_col"]:
        return _schema["table"], _schema["icao_col"], _schema["reg_col"], _schema["type_col"]
    if conn is None or time.time() < _reg_state["next_detect"]:
        return None, None, None, None
    if REG_TABLE and REG_ICAO_COL and (REG_REG_COL or REG_TYPE_COL):
        _schema.update({"table": REG_TABLE, "icao_col": REG_ICAO_COL, "reg_col": REG_REG_COL,
                        "type_col": REG_TYPE_COL, "source": "env"})
        _reg_log(f"[regdb] using env schema {REG_TABLE}({REG_ICAO_COL}, {REG_REG_COL}, {REG_TYPE_COL})")
        return REG_TABLE, REG_ICAO_COL, REG_REG_COL, REG_TYPE_COL
    cand_icao = ["ModeS", "ModeSCode", "Icao24", "ICAO24", "Icao", "ICAO", "Hex", "HEX", "Address", "ADDR"]
    cand_reg = ["Registration", "REGISTRATION", "Reg", "REG", "Tail", "TailNo", "TailNumber", "TailNum",
                "RegistrationMark", "RegMark"]
    cand_type = ["IcaoTypeCode", "ICAOTypeCode", "IcaoType", "ICAOType", "TypeCode", "AircraftType", "ACType", "Type"]
    try:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        tables.sort(key=lambda n: (0 if n.lower() == "aircraft" else 1, n.lower()))
        for t in tables:
            cols = [r[1] for r in conn.execute(f"PRAGMA table_info(\"{t}\")").fetchall()]
            lower = {c.lower(): c for c in cols}
            icao = next((lower[c.lower()] for c in cand_icao if c.lower() in lower), None)
            reg = next((lower[c.lower()] for c in cand_reg if c.lower() in lower), None)
            if not reg:
                reg = next((c for c in cols if "reg" in c.lower() or "tail" in c.lower()), None)
            typ = next((lower[c.lower()] for c in cand_type if c.lower() in lower), None)
            if icao and (reg or typ):
                _schema.update({"table": t, "icao_col": icao, "reg_col": reg, "type_col": typ, "source": "auto"})
                _reg_log(f"[regdb] detected schema: table={t}, icao={icao}, reg={reg}, type={typ}")
                return t, icao, reg, typ
        _reg_log(f"[regdb] no registration table found (tables: {tables})")
    except Exception as e:
        _reg_log(f"[regdb] schema detection error: {e}")
    _reg_state["next_detect"] = time.time() + 60
    return None, None, None, None


def _meta_cache_put(key, reg, typ, ttl):
    if len(_meta_cache) > REG_CACHE_MAX:
        now = time.time()
        for k in [k for k, v in _meta_cache.items() if v[0] <= now]:
            del _meta_cache[k]
        if len(_meta_cache) > REG_CACHE_MAX:
            _meta_cache.clear()
    _meta_cache[key] = (time.time() + ttl, reg, typ)


def lookup_meta(icao24):
    """Return (registration, type) for a hex code using BaseStation.sqb (cached)."""
    if not icao24:
        return None, None
    key = str(icao24).strip().upper()
    if len(key) != 6:
        return None, None
    now = time.time()
    if now >= _reg_state["next_check"]:
        # look at the database files every 30 s even when everything comes from the cache,
        # so a daily update (file changed) clears the cache
        _reg_state["next_check"] = now + 30
        with _reg_lock:
            _reg_connect()
    hit = _meta_cache.get(key)
    if hit and hit[0] > now:
        return hit[1], hit[2]
    reg = typ = None
    ttl = REG_MISS_TTL
    try:
        with _reg_lock:
            conn = _reg_connect()
            t, icao_col, reg_col, type_col = _detect_schema(conn)
            if conn is not None and t:
                sel = ", ".join([f'"{reg_col}"' if reg_col else "NULL", f'"{type_col}"' if type_col else "NULL"])
                sql = f'SELECT {sel} FROM "{t}" WHERE "{icao_col}" = ? LIMIT 1'
                row = conn.execute(sql, (key,)).fetchone() or conn.execute(sql, (key.lower(),)).fetchone()
                if row:
                    reg = (str(row[0]).strip() or None) if row[0] else None
                    typ = (str(row[1]).strip() or None) if row[1] else None
            if reg is None or typ is None:
                r_reg, r_typ = _ref_lookup(key)
                reg = reg or r_reg
                typ = typ or r_typ
            if conn is None and _ref_db.conn is None:
                ttl = 60   # neither database available right now: try again soon
            elif reg or typ:
                ttl = REG_HIT_TTL
    except Exception as e:
        _reg_log(f"[regdb] lookup failed: {e}", "lookup_err")
        ttl = 60
    _meta_cache_put(key, reg, typ, ttl)
    return reg, typ


def lookup_registration(icao24):
    return lookup_meta(icao24)[0]


def _enrich(objs):
    """Fill missing reg/type from BaseStation.sqb (feed values always win)."""
    try:
        for obj in objs:
            hexcode = str(obj.get("hex") or obj.get("icao24") or "").strip().upper()
            if hexcode and len(hexcode) == 6:
                reg, typ = lookup_meta(hexcode)
                if reg and not obj.get("reg"):
                    obj["reg"] = reg
                if typ and not obj.get("type"):
                    obj["type"] = typ
    except Exception as e:
        print(f"[enrich] failed: {e}", flush=True)
    return objs


# Debug pages are off unless DEBUG_API=1 is set in the environment.
@app.before_request
def _guard_debug_api():
    if request.path.startswith("/api/debug/") and not config.DEBUG_API:
        abort(404)


@app.route("/api/debug/reg")
@app.route("/api/debug/type")
def api_debug_reg():
    hexcode = (request.args.get('hex') or request.args.get('icao24') or "").strip().upper()
    with _reg_lock:
        conn = _reg_connect()
        t, icao_col, reg_col, type_col = _detect_schema(conn)
    reg, typ = lookup_meta(hexcode) if hexcode else (None, None)
    return jsonify({
        "version": APP_VERSION, "hex": hexcode, "reg": reg, "type": typ,
        "db_path": REG_DB_PATH, "db_exists": os.path.exists(REG_DB_PATH), "db_open": conn is not None,
        "ref_db_path": REF_DB_PATH, "ref_db_open": _ref_db.conn is not None,
        "table": t, "icao_col": icao_col, "reg_col": reg_col, "type_col": type_col,
        "schema_source": _schema.get("source"), "cache_entries": len(_meta_cache),
    })


@app.route("/api/debug/schema")
def api_debug_schema():
    try:
        with _reg_lock:
            conn = _reg_connect()
            if conn is None:
                return jsonify({"db_path": REG_DB_PATH, "error": "database not available"}), 500
            tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
            info = {t: [r[1] for r in conn.execute(f"PRAGMA table_info(\"{t}\")").fetchall()] for t in tables}
            t, icao_col, reg_col, type_col = _detect_schema(conn)
        return jsonify({"db_path": REG_DB_PATH, "tables": info,
                        "detected": {"table": t, "icao_col": icao_col, "reg_col": reg_col, "type_col": type_col,
                                     "source": _schema.get("source")}})
    except Exception as e:
        return jsonify({"db_path": REG_DB_PATH, "error": str(e)}), 500
# --- /Registration lookup ---

def _parse_colon_feed(text):
    # 0 ICAO24 | 2 Callsign | 7 Squawk | 8 Lat | 9 Lon | 12 FL | 13 ALT (Axxx) | 19 VR | 22 HDG | 27 SPEED
    out = []
    for raw in text.splitlines():
        raw = raw.strip()
        if not raw or raw.startswith('#'):
            continue
        parts = raw.split(':')
        try:
            hexcode = parts[0].strip().upper() if len(parts) > 0 else ''
            callsign = parts[2].strip() if len(parts) > 2 else ''
            squawk = parts[7].strip() if len(parts) > 7 else ''
            lat_s = parts[8].strip() if len(parts) > 8 else ''
            lon_s = parts[9].strip() if len(parts) > 9 else ''
            fl_s  = parts[12].strip() if len(parts) > 12 else ''
            alt_s = parts[13].strip() if len(parts) > 13 else ''
            vr_s  = parts[19].strip() if len(parts) > 19 else ''
            hdg_s = parts[22].strip() if len(parts) > 22 else ''
            spd_s = parts[27].strip() if len(parts) > 27 else ''
            mcp_s = parts[32].strip() if len(parts) > 32 else ''
            lat = float(lat_s) if lat_s else None
            lon = float(lon_s) if lon_s else None
            alt_ft = None
            if alt_s:
                if alt_s.startswith('A') and alt_s[1:].isdigit():
                    alt_ft = int(alt_s[1:]) * 100
                else:
                    try: alt_ft = float(alt_s)
                    except: alt_ft = None
            if alt_ft is None and fl_s:
                try:
                    fl_val = float(fl_s)
                    alt_ft = (round(fl_val/10.0)*100.0) if fl_val >= 1000 else (fl_val*100.0)
                except Exception:
                    pass
            hdg = float(hdg_s) if hdg_s else None
            gs = float(spd_s) if spd_s else None
            vr = float(vr_s) if vr_s else None
            # MCP selected altitude (column 32) — feet or hundreds
            sel_ft = None
            sel_hundreds = None
            try:
                if mcp_s:
                    _val = float(mcp_s)
                    if _val >= 0:
                        if _val >= 1000:
                            sel_ft = _val
                            sel_hundreds = int(round(_val/100.0))
                        else:
                            sel_hundreds = int(round(_val))
                            sel_ft = sel_hundreds * 100.0
            except Exception:
                sel_ft = None
                sel_hundreds = None
            obj = {"hex": hexcode, "flight": callsign, "squawk": squawk, "lat": lat, "lon": lon, "reg": lookup_registration(hexcode),
                   "alt_baro": alt_ft, "track": hdg, "gs": gs, "baro_rate": vr, "sel_alt_ft": sel_ft, "sel_alt_hundreds": sel_hundreds}
            out.append(obj)
        except Exception:
            continue
    return out

def fetch_data():
    while True:
        try:
            new_data = None
            new_err = None

            raw = b""
            try:
                # Connect to TCP provider (JSON per connection)
                with socket.create_connection((config.TCP_HOST, config.TCP_PORT), timeout=6.0) as s:
                    # Read until EOF
                    chunks = []
                    while True:
                        chunk = s.recv(65536)
                        if not chunk:
                            break
                        chunks.append(chunk)
                    raw = b"".join(chunks)
            except Exception as e:
                new_err = f"TCP read failed: {e}"
            if not raw and new_err is None:
                new_err = "Feed returned no data"

            if raw and new_err is None:
                try:
                    text = raw.decode("utf-8", errors="replace")
                except Exception as e:
                    text = ""
                    new_err = f"Decode failed: {e}"

                if text:
                    try:
                        data = json.loads(text)
                        is_json = True
                    except Exception as e:
                        data = text
                        is_json = False
                        new_err = f"Invalid JSON: {e}"

                    # Primary: new JSON feed as a top-level list of aircraft objects
                    if is_json and isinstance(data, list):
                        mapped = []
                        for obj in data:
                            if not isinstance(obj, dict):
                                continue
                            o = dict(obj)

                            # Normalize hex to upper-case
                            hexcode = str(o.get("hex") or o.get("icao24") or "").strip().upper()
                            if hexcode:
                                o["hex"] = hexcode

                            # Callsign (JSON: fli -> flight)
                            # (a null "fli" is no callsign - not the text "None"; the label then shows the ICAO24)
                            if o.get("fli") is not None and not (o.get("flight") or o.get("callsign") or o.get("ident")):
                                try:
                                    cs = str(o.get("fli")).strip()
                                    if cs and cs.lower() not in ("none", "null"):
                                        o["flight"] = cs
                                except Exception:
                                    pass

                            # Altitude (JSON: alt in feet)
                            if "alt" in o and o.get("alt") is not None and not any(
                                k in o for k in ("alt_baro", "baro_altitude", "altitude", "alt_geom")
                            ):
                                try:
                                    alt_val = float(o.get("alt"))
                                except Exception:
                                    alt_val = o.get("alt")
                                o["alt_baro"] = alt_val
                                o["altitude"] = alt_val

                            # Ground speed (JSON: spd in kt)
                            if "spd" in o and o.get("spd") is not None and not any(
                                k in o for k in ("gs", "speed", "ground_speed")
                            ):
                                try:
                                    spd_val = float(o.get("spd"))
                                except Exception:
                                    spd_val = o.get("spd")
                                o["gs"] = spd_val
                                o["speed"] = spd_val

                            # Track / heading (JSON: trk in degrees)
                            if "trk" in o and o.get("trk") is not None and not any(
                                k in o for k in ("track", "heading", "true_heading")
                            ):
                                o["track"] = o.get("trk")

                            # Vertical rate (JSON: vrt in ft/min)
                            if "vrt" in o and o.get("vrt") is not None and not any(
                                k in o for k in ("baro_rate", "vert_rate", "vertical_rate")
                            ):
                                o["baro_rate"] = o.get("vrt")

                            # Squawk (JSON: squ)
                            if "squ" in o and o.get("squ") is not None and not any(
                                k in o for k in ("squawk", "sqk", "mode_a", "squawk_code")
                            ):
                                o["squawk"] = str(o.get("squ"))

                            # Type code (JSON: typ)
                            if "typ" in o and o.get("typ") and "type" not in o:
                                o["type"] = o.get("typ")

                            # Registration (JSON: reg)
                            if "reg" in o and o.get("reg"):
                                o["reg"] = o.get("reg")

                            # Selected altitude (JSON: alts in feet) -> sel_alt_ft + sel_alt_hundreds
                            if "alts" in o and o.get("alts") is not None:
                                try:
                                    v = float(o.get("alts"))
                                except Exception:
                                    v = None
                                if v is not None and v >= 0:
                                    o["sel_alt_ft"] = v
                                    sel_h = None
                                    if v >= 1000:
                                        sel_h = int(round(v / 100.0))
                                    elif v <= 600:
                                        sel_h = int(round(v))
                                    if sel_h is not None:
                                        o["sel_alt_hundreds"] = sel_h

                            mapped.append(o)

                        filtered = [x for x in mapped if _within_range(x)]

                        _enrich(filtered)

                        new_data = {"now": time.time(), "aircraft": filtered}
                        new_err = None

                    # Legacy or fallback formats (dict or string) — reuse old logic where useful
                    elif is_json and isinstance(data, dict):
                        ac = data.get("aircraft", data.get("planes", data.get("ac", [])))
                        if isinstance(ac, list):
                            filtered = [x for x in ac if _within_range(x)]
                            _enrich(filtered)
                            new_data = {"now": data.get("now", time.time()), "aircraft": filtered}
                            new_err = None
                        else:
                            new_err = "No aircraft list in JSON"
                    else:
                        # Treat as colon feed using legacy parser
                        ac = _parse_colon_feed(data if isinstance(data, str) else "")
                        filtered = [x for x in ac if _within_range(x)]
                        _enrich(filtered)
                        new_data = {"now": time.time(), "aircraft": filtered}
                        new_err = None

            # Only update cache if we actually got new_data.
            # On transient errors we keep previous targets and just update error info.
            if new_data is not None:
                _ehs.set_feed(new_data.get("aircraft") or [])     # JSON-feed positions as references
                _merge_live(new_data.get("aircraft") or [])      # then the fresher ADS-B positions
                _mark_movements(new_data.get("aircraft") or [])  # go-arounds / landings / departures
                try:
                    _replay.add(new_data.get("aircraft") or [], commb=_commb_for_replay)   # the replay recorder
                except Exception as e:
                    print(f"[replay] {e}", flush=True)
                _cache["data"] = new_data
                _cache["err"] = new_err
                _cache["ok_ts"] = time.time()
            else:
                if new_err:
                    _cache["err"] = new_err

        except Exception as e:
            _cache["err"] = str(e)

        if _cache["err"] and _cache["err"] != _cache.get("_logged_err"):
            print(f"[feed] {_cache['err']}", flush=True)
        if not _cache["err"] and _cache.get("_logged_err"):
            print("[feed] recovered", flush=True)
        _cache["_logged_err"] = _cache["err"]
        _cache["ts"] = time.time()
        time.sleep(max(1, config.POLL_SECONDS))

# Flight tracks (tracks.py) and the Beast reader (ehs.py): Comm-B values for the TopSky
# extended label, and ADS-B positions for the scope and the history line
_tracks = tracks.TrackStore(config.TRACKS_DB_PATH, config.TRACKS_HOURS)
_tracks.start()
_ehs = ehs.EhsReceiver(config.BEAST_HOST, config.BEAST_PORT, config.MAG_DECLINATION,
                       center=(config.CENTER_LAT, config.CENTER_LON))
_ehs.on_position = lambda icao, t, lat, lon, alt: _tracks.add(icao, t, lat, lon, alt, tracks.SRC_ADSB)
_ehs.start()
# EFHK go-arounds (the GA mark in the labels), landings and departures (EFHK traffic window)
# the replay recorder (replay.py): every second, every aircraft within REPLAY_RANGE_NM, kept REPLAY_DAYS
_replay = replay.ReplayRecorder(config.REPLAY_DIR, config.REPLAY_DAYS, config.REPLAY_RANGE_NM,
                                (config.CENTER_LAT, config.CENTER_LON), config.REPLAY_MIN_FREE_GB)
_replay.start()
# the flight log (flightlog.py): the recorded flights kept FLIGHTLOG_DAYS (2 years) for the flight search
_flightlog = flightlog.FlightLog(config.FLIGHTLOG_DIR, _replay, config.FLIGHTLOG_DAYS)
_flightlog.start()


def _movement_event(ev):
    _tracks.add_event(ev)
    _replay.add_event(ev)


_moves = movements.MovementDetector(on_event=_movement_event)


def _commb_for_replay(icao):
    """The extended label's Comm-B values of one aircraft for the replay (without the ages), or None."""
    d = _ehs.get(icao)
    if not any(d.get(k) for k in ("b50", "b60", "sel", "ap", "nacp", "wspd", "temp")):
        return None
    out = {k: v for k, v in d.items() if k not in ("icao", "ehs", "decl") and v is not None}
    for k in ("b50", "b60"):
        if out.get(k):
            out[k] = {kk: vv for kk, vv in out[k].items() if kk != "age"}
    return out


def _mark_movements(objs):
    _moves.update(objs)
    for o in objs:
        g = _moves.ga_info(str(o.get("hex") or "").upper())
        if g:
            o["ga"] = g


def _qnh_keeper():
    """The EFHK QNH for the movement detector (pressure altitude -> MSL), every 5 minutes."""
    time.sleep(3)                       # started while the module is still loading
    while True:
        wait = 300
        try:
            e = wx_get("EFHK")
            q = _parse_qnh(e["metar"]) if e["metar"] else None
            _moves.set_qnh(q)
            if e["metar"]:
                _replay.add_metar("EFHK", e["metar"])
            if q is None:
                wait = 60
        except Exception as e:
            print(f"[movements] QNH: {e}", flush=True)
            wait = 60
        time.sleep(wait)


def _merge_live(objs):
    """Fresh ADS-B positions / velocities from the Beast feed replace the JSON feed's (which are
    up to 2 s old); aircraft without them (MLAT, no Beast feed) keep the JSON values and those
    positions go to the track recorder."""
    now = time.time()
    for o in objs:
        hx = str(o.get("hex") or "").upper()
        if len(hx) != 6:
            continue
        p, v = _ehs.fresh(hx)
        if p:
            o["lat"], o["lon"] = round(p[1], 5), round(p[2], 5)
            if p[3] is not None:
                o["alt_baro"] = o["altitude"] = p[3]
            o["pos_src"] = "adsb"
        if v:
            if v[1] is not None:
                o["gs"] = o["speed"] = v[1]
            if v[2] is not None:
                o["track"] = round(v[2], 1)
            if v[3] is not None:
                o["baro_rate"] = v[3]
        if not p and o.get("lat") is not None and o.get("lon") is not None:
            try:
                alt = o.get("alt_baro")
                _tracks.add(hx, now, float(o["lat"]), float(o["lon"]),
                            int(float(alt)) if alt is not None else None, tracks.SRC_FEED)
            except (TypeError, ValueError):
                pass
    return objs

threading.Thread(target=fetch_data, daemon=True).start()
threading.Thread(target=_qnh_keeper, daemon=True).start()

# --- OurAirports loader: headered or headerless ---
_navaids_cache = {"airports": [], "navaids": [], "fixes": []}
_navaids_counts = {"airports": 0, "navaids": 0, "fixes": 0}
_navaids_sources = {"airports": None, "navaids": None, "fixes": None}

def _read_rows_any(path):
    rows = []
    try:
        with open(path, newline='', encoding="utf-8-sig") as f:
            r = csv.reader(f)
            for row in r:
                rows.append(row)
    except Exception as e:
        print(f"[navaids] csv.reader failed for {path}: {e}", file=sys.stderr)
    return rows

def _index_from_header(header):
    idx = {"lat": None, "lon": None, "ident": None, "name": None, "type": None}
    if not header: return idx
    lower = [c.strip().lower() for c in header]
    for i, col in enumerate(lower):
        if "latitude" in col or col == "lat" or col == "y": idx["lat"] = i
        if "longitude" in col or col == "lon" or col == "x": idx["lon"] = i
        if col in ("ident","identifier","fix_ident","code"): idx["ident"] = i
        if col == "name": idx["name"] = i
        if col == "type" or col == "category": idx["type"] = i
    return idx

def _fallback_indices_for(fname):
    fn = (fname or "").lower()
    if "airport" in fn:
        return {"ident":1, "type":2, "name":3, "lat":4, "lon":5}
    if "navaid" in fn:
        return {"ident":2, "type":4, "name":3, "lat":6, "lon":7}
    return {"ident":1, "type":None, "name":2, "lat":-2, "lon":-1}

def _safe_float(s):
    try:
        return float(str(s).strip().strip('"'))
    except Exception:
        return None

def _guess_lat_lon(row):
    lat = lon = None
    for v in row:
        f = _safe_float(v)
        if f is None: continue
        if -90 <= f <= 90 and lat is None:
            lat = f; continue
        if -180 <= f <= 180 and lon is None:
            lon = f; continue
    return lat, lon

def _load_csv_norm(path, fname_hint=None):
    out = []
    rows = _read_rows_any(path)
    if not rows: return out
    header_candidate = rows[0]
    has_header = any(isinstance(c, str) and c and any(k in c.lower() for k in ("lat","lon","name","ident","type","longitude","latitude")) for c in header_candidate)
    start = 1 if has_header else 0
    idx = _index_from_header(header_candidate) if has_header else _fallback_indices_for(fname_hint or path)
    for row in rows[start:]:
        if not row or len(row) < 2: continue
        def get_idx(i):
            if i is None: return ""
            if i == -1: return row[-1] if len(row)>=1 else ""
            if i == -2: return row[-2] if len(row)>=2 else ""
            return row[i] if i < len(row) else ""
        lat = _safe_float(get_idx(idx.get("lat")))
        lon = _safe_float(get_idx(idx.get("lon")))
        if lat is None or lon is None:
            lat2, lon2 = _guess_lat_lon(row)
            lat = lat if lat is not None else lat2
            lon = lon if lon is not None else lon2
        if lat is None or lon is None: continue
        ident = str(get_idx(idx.get("ident")) or "").strip().strip('"')
        name  = str(get_idx(idx.get("name")) or ident).strip().strip('"')
        typ   = str(get_idx(idx.get("type")) or "").strip().strip('"').lower()
        out.append({"ident": ident, "name": name or ident, "type": typ, "lat": lat, "lon": lon})
    return out

def _resolve_data_file(fname):
    candidates = []
    here = os.path.dirname(__file__)
    env = (config.NAV_DATA_DIR or "").strip() or None
    for base in [here, os.getcwd()] + ([env] if env else []):
        if not base: continue
        p1 = os.path.join(base, "data", fname)
        p2 = os.path.join(base, fname)
        candidates.extend([p1, p2])
    for p in candidates:
        if os.path.exists(p) and os.path.getsize(p) > 0:
            return p
    return None

# --- AIP Finland (navdata.py, from 2026-11-05) ---
# When the AIP data are installed (data/navdata), the navaids and IFR points inside the Finnish FIR come
# from them (the old navaids.csv rows there are dropped; outside Finland they stay); the IFR points, the
# ATS routes and the FIR, TMA / CTA / CTR, sector and P / R / D lines come only from the AIP (the old
# waypoints.csv, efhk_ats and efhk_fir were retired on 2026-11-05). A thread checks once a day for a new
# AIRAC amendment.
_navdata = {"meta": None, "fir": None, "last_check": None, "error": None, "message": None}


def _navdata_refresh():
    _navdata["meta"] = navdata.installed(navdata.OUT_DIR)
    _navdata["fir"] = navdata.fir_ring(navdata.OUT_DIR) if _navdata["meta"] else None


def _in_fi(lat, lon):
    return bool(_navdata["fir"]) and navdata.inside_fir(_navdata["fir"], lat, lon)


def _load_navaids():
    _navdata_refresh()
    files = {
        "airports": _resolve_data_file("airports.csv"),
        "navaids":  _resolve_data_file("navaids.csv"),
        "fixes":    _resolve_data_file("waypoints.csv"),
    }
    for key, path in files.items():
        rows = _load_csv_norm(path, fname_hint=os.path.basename(path) if path else None) if path else []
        if key != "airports" and _navdata["fir"]:
            rows = [r for r in rows if not _in_fi(r["lat"], r["lon"])]
            aip = os.path.join(navdata.OUT_DIR, "navaids.csv" if key == "navaids" else "points.csv")
            try:
                with open(aip, newline="", encoding="utf-8") as fh:
                    for r in csv.DictReader(fh):
                        rows.append({"ident": r["ident"], "name": r.get("name") or r["ident"],
                                     "type": (r.get("type") or "").lower(), "lat": float(r["latitude_deg"]),
                                     "lon": float(r["longitude_deg"]), "src": "aip"})
                path = (f"{path} (outside Finland) + " if path else "") + aip
            except (OSError, ValueError, KeyError) as e:
                print(f"[navdata] {aip}: {e}", file=sys.stderr)
        _navaids_cache[key] = rows
        _navaids_counts[key] = len(rows)
        _navaids_sources[key] = path
        print(f"[navaids] {key}: {len(rows)} from {path or 'N/A'}", file=sys.stderr)

_load_navaids()


def _overlay_dirs():
    d = os.path.join(navdata.OUT_DIR, "overlays")
    return [d] if _navdata["meta"] and os.path.isdir(d) else []


def _overlay_version():
    m = _navdata["meta"]
    return (m.get("package", "") + "@" + m.get("fetched", "")) if m else "none"


_labels_cache = {"ver": None, "body": None}


@app.route("/api/airspace_labels")
def api_airspace_labels():
    """The labels of the AIP airspaces (LIMITS on the scope): name, class, upper / lower limit and the point
    inside each area farthest from its edges, with how many NM are free around it (navdata.labels).
    Cacheable: the page asks with ?v=<data version>."""
    ver = _overlay_version()
    if _labels_cache["ver"] != ver:
        _labels_cache.update(ver=ver, body=navdata.labels(navdata.OUT_DIR) if _navdata["meta"] else [])
    resp = _json_response({"ver": ver, "labels": _labels_cache["body"]})
    resp.headers["Cache-Control"] = "public, max-age=86400"
    return resp


def _navdata_keeper():
    """Check the AIP once a day (first 60 s after the start) and install a new amendment when it takes
    effect; a failed check is tried again after NAVDATA_RETRY_MIN (60 min). NAVDATA_AUTO=0 switches this
    off (navdata.py can still be run by hand)."""
    if not config.NAVDATA_AUTO:
        return
    time.sleep(60)
    while True:
        wait = max(1.0, config.NAVDATA_CHECK_HOURS) * 3600
        try:
            changed, meta, msg = navdata.update(log=lambda t: print(t, file=sys.stderr))
            _navdata.update(last_check=time.time(), error=None, message=msg)
            try:                                      # the next amendment (listed in advance)
                _navdata["next"] = navdata.next_package()
            except Exception:
                pass
            print(f"[navdata] {msg}", file=sys.stderr)
            if changed:
                _load_navaids()
                if _overlays_reload:
                    _overlays_reload()
        except Exception as e:                        # network, parse or check failure: keep the old data
            _navdata.update(last_check=time.time(), error=str(e)[:300])
            print(f"[navdata] check failed: {e}", file=sys.stderr)
            wait = min(wait, max(5.0, config.NAVDATA_RETRY_MIN) * 60)   # a failed check is tried again sooner
        _navdata["next_check"] = time.time() + wait
        time.sleep(wait)

@app.route("/api/navaids")
def api_navaids():
    """Airports / navaids / waypoints within nmr NM of clat,clon (default: radar center).
    raw=1 returns everything (large: the airport file covers the whole world)."""
    if request.args.get('raw') == '1':
        return jsonify({k: _navaids_cache.get(k, []) for k in ["airports", "navaids", "fixes"]})
    try:
        nmr = max(1.0, min(2000.0, float(request.args.get('nmr', '100'))))
    except Exception:
        nmr = 100.0
    try:
        clat = float(request.args.get('clat')) if request.args.get('clat') is not None else config.CENTER_LAT
        clon = float(request.args.get('clon')) if request.args.get('clon') is not None else config.CENTER_LON
    except Exception:
        clat, clon = config.CENTER_LAT, config.CENTER_LON
    # Cheap bounding-box test first, exact distance only for the few rows inside it
    dlat = nmr / 60.0
    dlon = nmr / (60.0 * max(0.01, cos(radians(clat))))
    def within(r):
        lat, lon = r.get('lat'), r.get('lon')
        if lat is None or lon is None or abs(lat - clat) > dlat:
            return False
        if dlon < 180 and abs(((lon - clon + 540.0) % 360.0) - 180.0) > dlon:
            return False
        return _nm_distance(clat, clon, lat, lon) <= nmr
    return jsonify({k: [r for r in _navaids_cache.get(k, []) if within(r)] for k in ["airports", "navaids", "fixes"]})

@app.route("/api/navaids_meta")
def api_navaids_meta():
    m = _navdata["meta"] or {}
    return jsonify({"counts": _navaids_counts, "sources": _navaids_sources,
                    "navdata": {"installed": bool(m), "package": m.get("package"), "effective": m.get("effective"),
                                "amdt": m.get("amdt"), "fetched": m.get("fetched"), "counts": m.get("counts"),
                                "source": m.get("source"), "last_check": _navdata["last_check"],
                                "message": _navdata["message"], "error": _navdata["error"]}})

@app.route("/")
def index():
    return render_template("index.html",
                           center_lat=config.CENTER_LAT,
                           center_lon=config.CENTER_LON,
                           version=APP_VERSION,
                           asset_tag=ASSET_TAG)


@app.route("/app")
def mobile_app():
    """The radar for a phone (templates/app.html, static/js/app.js, static/css/app.css): the same scope,
    full screen, touch, every choice in one menu; its own settings in the browser."""
    return render_template("app.html",
                           center_lat=config.CENTER_LAT,
                           center_lon=config.CENTER_LON,
                           version=APP_VERSION,
                           asset_tag=ASSET_TAG)


@app.route("/app.webmanifest")
def app_manifest():
    """Add to Home Screen: opens /app full screen like an app."""
    man = {"name": "RADAR", "short_name": "RADAR", "description": "ADS-B radar around EFHK",
           "start_url": "/app", "scope": "/app", "display": "standalone", "orientation": "any",
           "background_color": "#cfcfcf", "theme_color": "#cfcfcf",
           "icons": [{"src": f"/static/icons/app-192.png?v={ASSET_TAG}", "sizes": "192x192", "type": "image/png"},
                     {"src": f"/static/icons/app-512.png?v={ASSET_TAG}", "sizes": "512x512", "type": "image/png"},
                     {"src": f"/static/icons/app-512.png?v={ASSET_TAG}", "sizes": "512x512", "type": "image/png",
                      "purpose": "maskable"}]}
    return Response(json.dumps(man), mimetype="application/manifest+json")

def _json_response(obj):
    """JSON, gzip-compressed when the browser accepts it (the aircraft list is asked every second:
    about 60 kB with 150 aircraft, 8 kB compressed)."""
    raw = json.dumps(obj, separators=(",", ":")).encode()
    if len(raw) > 1500 and "gzip" in (request.headers.get("Accept-Encoding") or ""):
        resp = Response(gzip.compress(raw, 1), mimetype="application/json")
        resp.headers["Content-Encoding"] = "gzip"
    else:
        resp = Response(raw, mimetype="application/json")
    resp.headers["Vary"] = "Accept-Encoding"
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/aircraft")
def api_aircraft():
    now = time.time()
    feed_age = (now - _cache["ok_ts"]) if _cache["ok_ts"] else None
    out = dict(_cache["data"]) if _cache["data"] is not None else {"now": now, "aircraft": []}
    out["feed_age"] = round(feed_age, 1) if feed_age is not None else None
    out["version"] = APP_VERSION
    out["asset"] = ASSET_TAG                 # the page compares it with its own: a new version → reload (radar.js)
    if _cache["err"]:
        out["error"] = _cache["err"]
    # Short outages keep the last picture; after FEED_STALE_SECONDS the old targets are dropped
    # so a dead feed is visible instead of showing frozen aircraft.
    if feed_age is None or feed_age > config.FEED_STALE_SECONDS:
        out["aircraft"] = []
        out["feed_lost"] = True
    return _json_response(out)


# --- METAR / TAF (same NOAA tgftp source and parsing as MODE-S Wind) ---
# One cache per airport, shared by all viewers: fetched only when someone asks (Auto QNH,
# the METAR & TAF window), at most every 10 minutes (2 minutes after a failure). On a
# failure the last good report is kept and the error is passed on.
WX_REFRESH_SEC = 600
WX_RETRY_SEC = 120
WX_MAX_STATIONS = 50
TAF_URL = os.environ.get("TAF_URL", "https://tgftp.nws.noaa.gov/data/forecasts/taf/stations/{icao}.TXT")
_wx = {}                       # ICAO -> entry
_wx_lock = threading.Lock()    # protects _wx; each entry has its own lock for the fetch


def _parse_qnh(metar_text):
    """QNH in hPa from a METAR: Q-group (Q1013) or A-group in inHg (A2992). None if missing."""
    m = re.search(r"\bQ(\d{3,4})\b", metar_text)
    if m:
        v = float(m.group(1))
    else:
        m = re.search(r"\bA(\d{4})\b", metar_text)
        if not m:
            return None
        v = round(float(m.group(1)) / 100.0 * 33.8639, 1)
    return v if 900 <= v <= 1100 else None


def _fetch_text(url):
    """A NOAA station file: line 1 is the date/time, the rest the report."""
    req = urllib.request.Request(url, headers={"User-Agent": f"adsb_radar/{APP_VERSION}"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        raw = resp.read().decode("utf-8", errors="replace").strip()
    lines = raw.splitlines()
    return "\n".join(l.rstrip() for l in lines[1:]).strip() if len(lines) > 1 else raw


def _wx_fetch(e):
    icao, now, errs = e["icao"], time.time(), []
    for kind, url in (("metar", config.METAR_URL), ("taf", TAF_URL)):
        try:
            text = _fetch_text(url.format(icao=icao))
            if not text:
                raise ValueError("empty report")
            e[kind], e[kind + "_ok_ts"], e[kind + "_err"] = text, now, None
        except Exception as ex:
            msg = "not available" if "404" in str(ex) else str(ex)
            e[kind + "_err"] = msg
            errs.append(f"{kind.upper()} {msg}")
    # a network error: try again in 2 min; "not available" (no such report, e.g. no TAF): 10 min
    hard = any(e[k + "_err"] and e[k + "_err"] != "not available" for k in ("metar", "taf"))
    e["next_fetch"] = now + (WX_RETRY_SEC if hard else WX_REFRESH_SEC)
    msg = "; ".join(errs) or None
    if msg != e.get("_logged"):
        print(f"[wx] {icao}: {msg or 'OK again'}", flush=True)
    e["_logged"] = msg


def wx_get(icao):
    """METAR / TAF entry of one airport (fetched if older than the refresh time)."""
    icao = (icao or "").strip().upper()
    with _wx_lock:
        e = _wx.get(icao)
        if e is None:
            if len(_wx) >= WX_MAX_STATIONS:          # forget the least recently used
                del _wx[min(_wx, key=lambda k: _wx[k]["used"])]
            e = _wx[icao] = {"icao": icao, "metar": None, "taf": None, "metar_ok_ts": 0.0, "taf_ok_ts": 0.0,
                             "metar_err": None, "taf_err": None, "next_fetch": 0.0, "lock": threading.Lock()}
        e["used"] = time.time()
    with e["lock"]:
        if time.time() >= e["next_fetch"]:
            _wx_fetch(e)
        return dict(e)


def _obs_time(text):
    t = re.search(r"\b(\d{6})Z\b", text or "")
    return (t.group(1) + "Z") if t else None


@app.route("/api/qnh")
def api_qnh():
    e = wx_get(config.METAR_STATION)
    qnh = _parse_qnh(e["metar"]) if e["metar"] else None
    age = (time.time() - e["metar_ok_ts"]) if e["metar_ok_ts"] else None
    err = e["metar_err"] or (None if qnh is not None or not e["metar"] else "no QNH in METAR")
    return jsonify({"station": e["icao"], "qnh": qnh, "obs_time": _obs_time(e["metar"]),
                    "metar": e["metar"], "age_sec": round(age) if age is not None else None, "error": err})


@app.route("/api/wx")
def api_wx():
    """METAR and TAF of one airport for the METAR & TAF window (?icao=EFHK)."""
    icao = (request.args.get("icao") or config.METAR_STATION).strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9]{3}", icao):
        return jsonify({"icao": icao, "error": "ICAO code must be 4 letters/digits, e.g. EFHK"}), 400
    e = wx_get(icao)
    now = time.time()
    age = lambda ts: round(now - ts) if ts else None
    return jsonify({"icao": icao, "metar": e["metar"], "taf": e["taf"],
                    "metar_time": _obs_time(e["metar"]), "taf_time": _obs_time(e["taf"]),
                    "metar_age": age(e["metar_ok_ts"]), "taf_age": age(e["taf_ok_ts"]),
                    "metar_error": e["metar_err"], "taf_error": e["taf_err"]})


# --- EFHK traffic: landings and departures from MODE-S Wind's database ---
# MODE-S Wind (same machine) records every EFHK landing (approach_history: runway, go-arounds)
# and the departures whose climb it measured (departure_profiles; a departure with fewer than
# three altitude bands of Comm-B data is not stored there, so a few are missing). Read-only.
EFHK_RUNWAYS = [   # from MODE-S Wind collector/windshear.py
    ("04L", 47, 60.3129, 24.9039), ("04R", 47, 60.3113, 24.9364),
    ("22L", 227, 60.3307, 24.9791), ("22R", 227, 60.3311, 24.9439),
    ("15", 152, 60.3303, 24.9645), ("33", 323, 60.3071, 24.9883),
]
TRAFFIC_HOURS = (1, 3, 6, 12, 24)
TRAFFIC_CACHE_SEC = 30
_msw_db = _ReadOnlyDb("MODE-S Wind database", config.MSW_DB_PATH)
_msw_lock = threading.Lock()
_traffic_cache = {}


def _dep_runway(lat, lon, track):
    """Runway of a climb-out from its first position and initial track (as MODE-S Wind):
    the runway of that direction (within 25 deg) whose extended centreline is nearest (<= 1 NM)."""
    if lat is None or lon is None or track is None:
        return None
    best = None
    for name, hdg, tlat, tlon in EFHK_RUNWAYS:
        if abs(((track - hdg) + 540.0) % 360.0 - 180.0) > 25.0:
            continue
        # cross-track distance from the runway's centreline (flat earth, a few NM)
        dn = (lat - tlat) * 60.0
        de = (lon - tlon) * 60.0 * cos(radians(tlat))
        xt = abs(-dn * sin(radians(hdg)) + de * cos(radians(hdg)))
        if xt <= 1.0 and (best is None or xt < best[0]):
            best = (xt, name)
    return best[1] if best else None


def _efhk_traffic(kind, hours):
    """(rows, note): MODE-S Wind's landings / departures, completed with the radar's own
    (movements.py) where MODE-S Wind has none for that aircraft within 10 minutes."""
    since = time.time() - hours * 3600
    rows, note = [], None
    try:
        _msw_rows(kind, since, rows)
    except Exception as e:
        note = str(e) if isinstance(e, FileNotFoundError) else f"MODE-S Wind database: {e}"
        _reg_log(f"[traffic] {note}", "traffic")
        rows = []
    kinds = ("arr", "dep") if kind == "both" else (kind,)
    for ev in _tracks.events(since, kinds):
        if any(r["kind"] == ev["kind"] and (r["icao"] or "").upper() == ev["icao"] and abs(r["t"] - ev["t"]) <= 600
               for r in rows):
            continue
        rows.append({"t": ev["t"], "kind": ev["kind"], "icao": ev["icao"], "callsign": ev["callsign"], "reg": None,
                     "type": None, "rwy": ev["rwy"], "ga": ev["ga"] or 0, "own": True})
    for row in rows:
        row["icao"] = (row["icao"] or "").upper()
        row["callsign"] = (row["callsign"] or "").strip() or None
        if row["callsign"] and row["callsign"].lower() == "none":     # stored before 05.11.2026 from a null callsign
            row["callsign"] = None
        if not row["reg"] or not row["type"]:
            reg, typ = lookup_meta(row["icao"])
            row["reg"], row["type"] = row["reg"] or reg, row["type"] or typ
        row["t"] = round(row["t"])
    rows.sort(key=lambda x: x["t"], reverse=True)
    return rows, note


def _msw_rows(kind, since, rows):
    with _msw_lock:
        conn = _msw_db.get()
        _msw_db.changed = False
        if conn is None:
            raise FileNotFoundError("MODE-S Wind database not found")
        if kind in ("arr", "both"):
            for r in conn.execute(
                    "SELECT ts, icao, callsign, registration, aircraft_type, runway, go_arounds "
                    "FROM approach_history WHERE ts >= ? ORDER BY ts DESC LIMIT 3000", (since,)):
                rows.append({"t": r[0], "kind": "arr", "icao": r[1], "callsign": r[2], "reg": r[3],
                             "type": r[4], "rwy": r[5], "ga": r[6] or 0})
        if kind in ("dep", "both"):
            for r in conn.execute(
                    "SELECT ts, t_start, icao, callsign, registration, aircraft_type, track, lat, lon, shear_json "
                    "FROM departure_profiles WHERE ts >= ? AND ga = 0 ORDER BY ts DESC LIMIT 3000", (since,)):
                t = r[1] or r[0]
                if t < since:
                    continue
                rwy = None
                try:
                    sh = json.loads(r[9]) if r[9] else None
                    rwy = sh.get("rwy") if isinstance(sh, dict) else None
                except ValueError:
                    pass
                rows.append({"t": t, "kind": "dep", "icao": r[2], "callsign": r[3], "reg": r[4], "type": r[5],
                             "rwy": rwy or _dep_runway(r[7], r[8], r[6]), "ga": 0})


# --- Pilot reports (ARS / WXREP / SIGMET) and METAR windshear groups, from MODE-S Wind's database ---
# MODE-S Wind polls the FMI aviation weather page (ilmailusaa.fi) every 30 min and parses each message
# (collector/wx_reports.py: tables pilot_reports, metar_reports); read here read-only, the last 24 h.
REPORTS_CACHE_SEC = 60
_reports_cache = {"t": 0, "out": None}


def _wx_reports():
    since = time.time() - 24 * 3600
    with _msw_lock:
        conn = _msw_db.get()
        if conn is None:
            raise FileNotFoundError("MODE-S Wind database not found")
        reps = conn.execute(
            "SELECT ts, obs_ts, kind, ident, phen, place, lat, lon, lo_ft, hi_ft, near, raw FROM pilot_reports "
            "WHERE ts >= ? ORDER BY COALESCE(obs_ts, ts) DESC LIMIT 500", (since,)).fetchall()
        mets = conn.execute(
            "SELECT ts, raw, ws FROM metar_reports WHERE station = ? AND ts >= ? AND ws IS NOT NULL "
            "ORDER BY ts DESC LIMIT 200", (config.METAR_STATION, since)).fetchall()
        checked = conn.execute("SELECT MAX(fetched) FROM pilot_reports").fetchone()[0]
    keys = ("t", "obs_t", "kind", "ident", "phen", "place", "lat", "lon", "lo_ft", "hi_ft", "near", "raw")
    return {"reports": [dict(zip(keys, r)) for r in reps],
            "metars": [{"t": r[0], "raw": r[1], "ws": r[2]} for r in mets],
            "checked": checked, "station": config.METAR_STATION, "near_nm": 30, "error": None}


@app.route("/api/wx/reports")
def api_wx_reports():
    """The pilot reports of the last 24 h (Finland) and the EFHK METARs with a windshear group,
    newest first; the browser filters them (12 / 24 h, near EFHK, kinds)."""
    now = time.time()
    if _reports_cache["out"] is None or now - _reports_cache["t"] > REPORTS_CACHE_SEC:
        try:
            out = _wx_reports()
        except sqlite3.OperationalError as e:
            out = {"reports": [], "metars": [], "checked": None,
                   "error": f"MODE-S Wind has no pilot reports in its database yet ({e})"}
        except Exception as e:
            out = {"reports": [], "metars": [], "checked": None, "error": str(e)}
        _reports_cache.update(t=now, out=out)
    return _json_response(_reports_cache["out"])


@app.route("/api/efhk_traffic")
def api_efhk_traffic():
    """EFHK landings / departures of the last 1-24 h, newest first (?kind=arr|dep|both&hours=1|3|6|12|24)."""
    kind = request.args.get("kind", "both")
    kind = kind if kind in ("arr", "dep", "both") else "both"
    try:
        hours = int(request.args.get("hours", "3"))
    except ValueError:
        hours = 3
    hours = hours if hours in TRAFFIC_HOURS else 3
    key, now = (kind, hours), time.time()
    hit = _traffic_cache.get(key)
    if hit and now - hit[0] < TRAFFIC_CACHE_SEC:
        return jsonify(_traffic_only(hit[1]))
    try:
        rows, note = _efhk_traffic(kind, hours)
        out = {"kind": kind, "hours": hours, "now": round(now), "rows": rows,
               "arr": sum(1 for r in rows if r["kind"] == "arr"), "dep": sum(1 for r in rows if r["kind"] == "dep"),
               "error": None if rows else note, "note": note}
    except Exception as e:
        msg = f"EFHK traffic: {e}"
        _reg_log(f"[traffic] {msg}", "traffic")
        out = {"kind": kind, "hours": hours, "now": round(now), "rows": [], "arr": 0, "dep": 0, "error": msg}
    _traffic_cache[key] = (now, out)
    return jsonify(_traffic_only(out))


def _traffic_only(out):
    """?f=1: the rows of the aircraft in _flag_set() only (a copy; the cached answer stays whole)."""
    if request.args.get("f") != "1":
        return out
    only = _flag_set()
    rows = [r for r in out.get("rows") or [] if r.get("icao") in only]
    return dict(out, rows=rows, fl=True, arr=sum(1 for r in rows if r["kind"] == "arr"),
                dep=sum(1 for r in rows if r["kind"] == "dep"))


# --- What's new (doc/whats_new.md) ---
# "## v.DDMMYYYY — title" starts a version; the lines under it (bullets / paragraphs) are
# sent as they are and rendered in the browser. Read again only when the file changes.
WHATS_NEW_PATH = os.path.join(os.path.dirname(BASE_DIR), "doc", "whats_new.md")
_whats_new = {"mtime": None, "entries": []}


def _whats_new_entries():
    try:
        mt = os.path.getmtime(WHATS_NEW_PATH)
    except OSError:
        return []
    if mt != _whats_new["mtime"]:
        out, cur = [], None
        try:
            with open(WHATS_NEW_PATH, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
        except OSError:
            lines = []
        for line in lines:
            m = re.match(r"^##\s+(v\.\d{8})\s*(?:[\u2014-]\s*(.*))?$", line.strip())
            if m:
                cur = {"version": m.group(1), "title": (m.group(2) or "").strip(), "lines": []}
                out.append(cur)
            elif cur is not None:
                cur["lines"].append(line.rstrip())
        for e in out:
            while e["lines"] and not e["lines"][-1].strip():
                e["lines"].pop()
            while e["lines"] and not e["lines"][0].strip():
                e["lines"].pop(0)
            d = e["version"][2:]
            e["date"] = f"{d[4:]}-{d[2:4]}-{d[:2]}"
        out.sort(key=lambda e: e["date"], reverse=True)       # newest first, whatever the file order
        _whats_new.update({"mtime": mt, "entries": out})
    return _whats_new["entries"]


# --- User guides (doc/guides.md, the USER GUIDES tab of the What's new window; as in MODE-S Wind) ---
# Each guide: "## title", then key: value lines (file = a PDF in doc/, version, date YYYY-MM-DD,
# pages), a blank line and the description (bullets / **bold** / `code`). Only the listed PDFs are
# served (/doc/<file>); the link carries ?v=<file time> so a new version is never an old cached copy.
DOC_DIR = os.path.join(os.path.dirname(BASE_DIR), "doc")
GUIDES_PATH = os.path.join(DOC_DIR, "guides.md")
_guides = {"mtime": None, "list": []}


def _guides_list():
    try:
        mt = os.path.getmtime(GUIDES_PATH)
    except OSError:
        return []
    if mt != _guides["mtime"]:
        out, cur, head = [], None, False
        try:
            with open(GUIDES_PATH, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
        except OSError:
            lines = []
        for line in lines:
            m = re.match(r"^##\s+(.+?)\s*$", line)
            if m:
                cur = {"title": m.group(1), "lines": []}
                out.append(cur)
                head = True
                continue
            if cur is None:
                continue
            if head:
                kv = re.match(r"^(\w+)\s*:\s*(.*?)\s*$", line)
                if kv and kv.group(1).lower() in ("file", "version", "date", "pages"):
                    cur[kv.group(1).lower()] = kv.group(2)
                    continue
                if not line.strip():
                    continue
                head = False
            cur["lines"].append(line.rstrip())
        good = []
        for g in out:
            g["file"] = os.path.basename(g.get("file", ""))
            if not g["file"].lower().endswith(".pdf"):
                continue
            while g["lines"] and not g["lines"][-1].strip():
                g["lines"].pop()
            good.append(g)
        _guides.update({"mtime": mt, "list": good})
    res = []
    for g in _guides["list"]:
        try:
            st = os.stat(os.path.join(DOC_DIR, g["file"]))
        except OSError:
            continue                                   # listed but not in this checkout
        res.append(dict(g, url=f"/doc/{g['file']}?v={int(st.st_mtime)}", size=st.st_size))
    return res


def _about():
    """doc/about.md (the ABOUT tab): [{title, lines}] - one per '## ' section (the file's own heading and
    note before the first section are left out)."""
    try:
        with open(os.path.join(DOC_DIR, "about.md"), encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        if line.startswith("## "):
            out.append({"title": line[3:].strip(), "lines": []})
        elif out:
            out[-1]["lines"].append(line)
    return out


@app.route("/api/whatsnew")
def api_whatsnew():
    return jsonify({"version": APP_VERSION, "entries": _whats_new_entries()[:10], "guides": _guides_list(), "about": _about()})


@app.route("/doc/<name>")
def guide_pdf(name):
    """A user guide PDF - only the files listed in doc/guides.md."""
    if not any(g["file"] == name for g in _guides_list()):
        abort(404)
    resp = send_from_directory(DOC_DIR, name, mimetype="application/pdf", max_age=0)
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/api/ac/<icao>")
def api_ac(icao):
    """Comm-B / EHS values of one aircraft for the TopSky extended label (polled every 2 s
    while the mouse is on it or it is selected)."""
    return jsonify(_ehs.get(icao))


@app.route("/api/ehs_status")
def api_ehs_status():
    st = _ehs.status()
    st["tracks"] = _tracks.status()
    st["movements"] = _moves.status()
    st["replay"] = _replay.status()
    return jsonify(st)


@app.route("/api/replay/range")
def api_replay_range():
    """What the replay recorder has: the days on disk with their recorded minutes, first / last second."""
    days = _replay.days_info()
    return jsonify({"days": days, "first": next((d["first"] for d in days if d["first"]), None),
                    "last": next((d["last"] for d in reversed(days) if d["last"]), None),
                    "days_kept": config.REPLAY_DAYS, "range_nm": config.REPLAY_RANGE_NM, "error": _replay.error})


# Replay for everyone: a finished past chunk never changes, so the gzip bytes are kept (many viewers
# watching the same go-around cost one read), and one address may ask at most REPLAY_REQ_PER_MIN.
REPLAY_REQ_PER_MIN = 240
_replay_lru = {}            # (t0, min, step) -> gzip / raw bytes
_replay_lru_order = []
_replay_hits = {}           # ip -> [minute, count]
_replay_lock = threading.Lock()


def _replay_limited():
    ip = request.headers.get("X-Real-IP") or request.headers.get("X-Forwarded-For", "").split(",")[0].strip() or request.remote_addr
    m = int(time.time() // 60)
    with _replay_lock:
        h = _replay_hits.get(ip)
        if not h or h[0] != m:
            if len(_replay_hits) > 5000:
                _replay_hits.clear()
            h = _replay_hits[ip] = [m, 0]
        h[1] += 1
        return h[1] > REPLAY_REQ_PER_MIN


def _with_decl(chunk):
    """The magnetic declination at each aircraft (the extended label's magnetic track)."""
    for a in chunk["ac"].values():
        p = next((x for x in a["s"] if x[1] is not None), None)
        if p:
            try:
                a["decl"] = round(_ehs.decl.at(p[1], p[2]), 1)
            except Exception:
                pass
    return chunk


@app.route("/api/replay/chunk")
def api_replay_chunk():
    """All recorded aircraft for 1-10 minutes from ?t=<epoch>, every ?step=1|2|5|10 seconds (the replay)."""
    try:
        t = float(request.args.get("t", ""))
        minutes = max(1, min(10, int(request.args.get("min", "1"))))
        step = int(request.args.get("step", "1"))
    except ValueError:
        abort(400)
    if step not in (1, 2, 5, 10):
        abort(400)
    if _replay_limited():
        return jsonify({"error": "too many requests - wait a minute"}), 429
    t0 = int(t // 60) * 60
    finished = t0 + minutes * 60 < time.time() - 120
    gz = "gzip" in (request.headers.get("Accept-Encoding") or "")
    key = (t0, minutes, step)
    body = _replay_lru.get(key) if finished else None
    if body is None:
        raw = json.dumps(_with_decl(_replay.chunk(t0, minutes, step)), separators=(",", ":")).encode()
        body = (gzip.compress(raw, 5), raw)
        if finished:
            with _replay_lock:
                _replay_lru[key] = body
                _replay_lru_order.append(key)
                while len(_replay_lru_order) > 80:
                    _replay_lru.pop(_replay_lru_order.pop(0), None)
    resp = Response(body[0] if gz else body[1], mimetype="application/json")
    if gz:
        resp.headers["Content-Encoding"] = "gzip"
    resp.headers["Vary"] = "Accept-Encoding"
    resp.headers["Cache-Control"] = "public, max-age=86400" if finished else "no-store"
    return resp


@app.route("/api/replay/track/<icao>")
def api_replay_track(icao):
    """The history line of one aircraft in the replay: its flight around ?t= from the recording."""
    if not re.fullmatch(r"[0-9A-Fa-f]{6}", icao or ""):
        abort(400)
    try:
        t = float(request.args.get("t", ""))
    except ValueError:
        abort(400)
    if _replay_limited():
        return jsonify({"error": "too many requests - wait a minute"}), 429
    try:                                                   # ?t0=&t1=: just that span (a flight found by the search)
        a, b = float(request.args.get("t0", "")), float(request.args.get("t1", ""))
        if not (0 <= b - a <= 12 * 3600):
            abort(400)
        r = _json_response(_replay.track_between(icao, a, b))
        if b < time.time() - 120:
            r.headers["Cache-Control"] = "public, max-age=3600"
        return r
    except ValueError:
        pass
    r = _json_response(_replay.track(icao, t))
    if t + 3600 < time.time() - 120:
        r.headers["Cache-Control"] = "public, max-age=3600"
    return r


_flag_cache = {"key": None, "set": frozenset()}


def _flag_set():
    l, m = _rpf["list"] or {}, _rpf["mgf"] or {}
    key = (id(l), id(m))
    if _flag_cache["key"] != key:
        _flag_cache.update(key=key, set=frozenset(l.get("hex") or []) | frozenset((m.get("cat") or {}).keys()))
    return _flag_cache["set"]


def _old_flights_ok():
    """May this request read flights older than the replay (REPLAY_DAYS)? The place for a login later;
    now everyone may."""
    return True


@app.route("/api/flights")
def api_flights():
    """Flight search (the FLIGHT SEARCH window): the recorded flights between ?from= and ?to= (epoch) whose
    ICAO24, registration or callsign matches ?q= (empty = all; limits in flightlog.check_limits), newest first,
    at most 500; replay: true while the replay of the flight exists, id / trk: its light track in the log."""
    try:
        t1 = float(request.args.get("to") or time.time())
        t0 = float(request.args.get("from") or (t1 - 86400))
    except ValueError:
        abort(400)
    if t1 < t0:
        return jsonify({"error": "The end of the range is before its start."}), 400
    if _replay_limited() or (t1 - t0 > 31 * 86400 and any(_replay_limited() for _ in range(9))):
        return jsonify({"error": "Too many searches - wait a minute."}), 429
    only = _flag_set() if request.args.get("f") == "1" else None
    try:
        d = _flightlog.search(request.args.get("q") or "", t0, t1, limit=500, old_ok=_old_flights_ok(), only=only)
    except flightlog.SearchError as e:
        return jsonify({"error": str(e)}), 400
    d.update(t0=t0, t1=t1, q=request.args.get("q") or "")
    return _json_response(d)


@app.route("/api/flights/range")
def api_flights_range():
    """What the flight search can cover: the oldest flight (flight log or replay), the days kept by each."""
    rp_first = next((d["first"] for d in _replay.days_info() if d["first"]), None)
    lg_first = _flightlog.info().get("first")
    firsts = [x for x in (rp_first, lg_first) if x]
    if not _old_flights_ok():
        firsts = [max(x, time.time() - _replay.days * 86400) for x in firsts]
    return _json_response({"first": min(firsts) if firsts else None, "now": time.time(), "replay_days": _replay.days,
                           "log_days": _flightlog.days, "range_nm": config.REPLAY_RANGE_NM})


@app.route("/api/flights/track/<int:fid>")
def api_flight_track(fid):
    """The light track of a flight in the flight log (one point every 30 s): older flights have no replay."""
    if _replay_limited():
        return jsonify({"error": "too many requests - wait a minute"}), 429
    d = _flightlog.track(fid)
    if d is None:
        abort(404)
    if d["until"] < time.time() - _replay.days * 86400 and not _old_flights_ok():
        abort(403)
    r = _json_response(d)
    r.headers["Cache-Control"] = "public, max-age=3600"
    return r


@app.route("/api/replay/events")
def api_replay_events():
    """The go-arounds, landings and departures recorded between ?t0= and ?t1= (at most 2 days)."""
    try:
        t0, t1 = float(request.args.get("t0", "")), float(request.args.get("t1", ""))
    except ValueError:
        abort(400)
    if t1 < t0 or t1 - t0 > 2 * 86400:
        abort(400)
    return _json_response({"events": _replay.events_between(t0, t1)})


@app.route("/api/track/<icao>")
def api_track(icao):
    """Points of one flight for the history line: ?t=<epoch> picks the flight around that time
    (EFHK traffic window), default the latest; ?since=<epoch> only newer points (live updates)."""
    def num(k):
        try:
            return float(request.args.get(k)) if request.args.get(k) else None
        except ValueError:
            return None
    if not re.fullmatch(r"[0-9A-Fa-f]{6}", icao or ""):
        abort(400)
    return _json_response(_tracks.flight(icao, at=num("t"), since=num("since")))


# Register overlays endpoints
_overlays_reload = register_overlays(app, config.CENTER_LAT, config.CENTER_LON, os.path.join(BASE_DIR, 'data', 'overlays'),
                                     exclude_names={'efhk_coast_demo','efhk_ils_demo','Navaids','efhk_nav'},
                                     extra_dirs=_overlay_dirs, version=_overlay_version)
threading.Thread(target=_navdata_keeper, daemon=True).start()


# the RPF list (rpf.py): loaded at the start, checked once a day (first 90 s after the start)
_rpf = {"list": rpf.current(), "mgf": rpf.current_mgf(), "error": None}


def _rpf_keeper():
    if os.environ.get("RPF_AUTO", "1") in ("0", "false", "no"):
        return
    time.sleep(90)
    while True:
        try:
            changed, msg = rpf.update()
            if changed or not _rpf["list"] or not _rpf["mgf"]:
                _rpf["list"] = rpf.current()
                _rpf["mgf"] = rpf.current_mgf()
            _rpf["error"] = "; ".join(rpf.LAST_ERRORS)[:200] or None     # one source failed: the other's part is used
            print(f"[rpf] {msg}", file=sys.stderr)
        except Exception as e:                        # keep the old list
            _rpf["error"] = str(e)[:200]
            print(f"[rpf] check failed: {e}", file=sys.stderr)
        time.sleep(3600 if _rpf["error"] else 24 * 3600)   # a failed check is tried again after an hour


@app.route("/api/rpf")
def api_rpf():
    l = _rpf["list"] or {}
    resp = _json_response({"updated": l.get("updated"), "hex": l.get("hex", []), "cat": l.get("cat", {})})
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


@app.route("/api/rpf/state")
def api_rpf_state():
    ok = rpf.last_ok()
    return jsonify({"e": bool(_rpf["error"]), "old": bool(not ok or time.time() - ok > 3 * 86400)})


@app.route("/api/mgf")
def api_mgf():
    l = _rpf["mgf"] or {}
    resp = _json_response({"updated": l.get("updated"), "cat": l.get("cat", {})})
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


threading.Thread(target=_rpf_keeper, daemon=True).start()


# Active airspace (airact.py): the NAV WRNG NOTAMs and the AUP / UUP, checked every 30 min (first 75 s after
# the start); every changed result is kept, so a replay shows the areas active then.
_airact = {"last_check": None, "message": "", "error": None, "cache": {}}


def _airact_keeper():
    if os.environ.get("AIRACT_AUTO", "1") in ("0", "false", "no"):
        return
    time.sleep(75)
    while True:
        try:
            _airact.update(message=airact.update(), error=None, last_check=time.time(), cache={})
        except Exception as e:
            _airact.update(error=str(e)[:300], last_check=time.time())
            print(f"[airact] check failed: {e}", file=sys.stderr)
        _airact["next_check"] = time.time() + max(5.0, float(os.environ.get("AIRACT_CHECK_MIN", "30"))) * 60
        time.sleep(max(5.0, float(os.environ.get("AIRACT_CHECK_MIN", "30"))) * 60)


_STARTED = time.time()


# SNOWTAM (snowtam.py): the runway conditions of the IFR aerodromes, AIS Finland's AD 2 bulletin, checked
# every SNOWTAM_CHECK_MIN (30) minutes; first 80 s after the start
_snow = {"next_check": None, "cache": {}}


def _snowtam_keeper():
    if os.environ.get("SNOWTAM_AUTO", "1") in ("0", "false", "no"):
        return
    time.sleep(80)
    while True:
        try:
            snowtam.update(log=lambda t: print(t, file=sys.stderr))
        except Exception as e:                        # snowtam.update keeps its own STATUS
            print(f"[snowtam] {e}", file=sys.stderr)
        _snow["cache"] = {}
        wait = max(5.0, float(os.environ.get("SNOWTAM_CHECK_MIN", "30"))) * 60
        _snow["next_check"] = time.time() + wait
        time.sleep(wait)


@app.route("/api/snowtam")
def api_snowtam():
    """The SNOWTAM of ?icao= (an IFR aerodrome of the Helsinki FIR) in force now, or at ?t= (a replay):
    {icao, name, covered, snowtam: {rwys: [{t, rwy, cc, cov, depth, cond, width}], remarks, raw, t, h} | null,
    since, checked}. Cached per minute."""
    icao = (request.args.get("icao") or "EFHK").upper()[:4]
    try:
        t = float(request.args.get("t")) if request.args.get("t") else None
    except ValueError:
        abort(400)
    key = (icao, None if t is None else int(t // 60))
    c = _snow["cache"]
    if key not in c:
        if len(c) > 500:
            c.clear()
        d = snowtam.at(t)
        c[key] = {"icao": icao, "name": (d or {}).get("names", {}).get(icao),
                  "covered": bool(d and icao in d.get("aerodromes", [])),
                  "snowtam": (d or {}).get("snowtam", {}).get(icao), "since": (d or {}).get("since"),
                  "checked": snowtam.STATUS.get("checked"), "error": snowtam.STATUS.get("error"),
                  "at": t, "none_yet": d is None}
    resp = _json_response(c[key])
    resp.headers["Cache-Control"] = "no-cache" if t is None else "public, max-age=300"
    return resp


threading.Thread(target=_snowtam_keeper, daemon=True).start()


@app.route("/api/data_status")
def api_data_status():
    """The downloaded data: AIP Finland (installed AIRAC, last / next check, the next amendment) and the
    active-area sources NOTAM and AUP / UUP (last / next check, last change, count, error). Shown in the
    left pane's STATUS and the app's DATA section."""
    m = _navdata["meta"] or {}
    nx = _navdata.get("next")
    nd_next = _navdata.get("next_check") or (_STARTED + 60 if config.NAVDATA_AUTO else None)
    aa_next = _airact.get("next_check") or (_STARTED + 75 if os.environ.get("AIRACT_AUTO", "1") not in ("0", "false", "no") else None)
    ch = airact.last_change()
    st = airact.STATUS
    body = {
        "now": time.time(),
        "aip": {"installed": bool(m), "effective": m.get("effective"), "amdt": m.get("amdt"), "package": m.get("package"),
                "fetched": m.get("fetched"), "last_check": _navdata["last_check"], "next_check": nd_next,
                "next_airac": nx[1] if nx else None, "error": _navdata["error"]},
        "notam": {"last_check": (st.get("notam") or {}).get("checked"), "next_check": aa_next, "last_change": ch.get("notam"),
                  "n": (st.get("notam") or {}).get("n"), "error": (st.get("notam") or {}).get("error")},
        "aup": {"last_check": (st.get("aup") or {}).get("checked"), "next_check": aa_next, "last_change": ch.get("aup"),
                "n": (st.get("aup") or {}).get("n"), "files": (st.get("aup") or {}).get("files") or [],
                "error": (st.get("aup") or {}).get("error")},
        "snowtam": {"last_check": snowtam.STATUS.get("checked"), "error": snowtam.STATUS.get("error"),
                    "next_check": _snow["next_check"] or (_STARTED + 80 if os.environ.get("SNOWTAM_AUTO", "1") not in ("0", "false", "no") else None),
                    "n": snowtam.STATUS.get("n"), "aerodromes": snowtam.STATUS.get("aerodromes"),
                    "last_change": snowtam.last_change()},
        "flightlog": _flightlog.info(),
        "regdb": _regdb_status(),
    }
    resp = _json_response(body)
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/api/airspace_active")
def api_airspace_active():
    """The areas active at ?t=<epoch> (default now; a replay asks its own time): ids with levels and until,
    temporary circles, when the sources were checked. Cached per minute."""
    try:
        t = float(request.args.get("t")) if request.args.get("t") else time.time()
    except ValueError:
        abort(400)
    key = int(t // 60)
    c = _airact["cache"]
    if key not in c:
        if len(c) > 500:
            c.clear()
        c[key] = airact.active_at(key * 60 + 30)
    body = dict(c[key], message=_airact["message"], error=_airact["error"], last_check=_airact["last_check"])
    resp = _json_response(body)
    resp.headers["Cache-Control"] = "public, max-age=60"
    return resp


threading.Thread(target=_airact_keeper, daemon=True).start()
if __name__ == "__main__":
    app.run(host=config.HOST, port=config.PORT, debug=False)
