"""flightlog.py - the flight log: every flight of the replay recording, kept FLIGHTLOG_DAYS (731) days,
while the replay itself (every second) is kept 30 days. For the FLIGHT SEARCH.

One SQLite file (data/flightlog/flightlog.db, not in git). Table "flights": one row per flight (an aircraft
and callsign while seen with gaps of at most replay.FLIGHT_GAP_SEC): ICAO24, callsign, registration (also
without the dash, reg_n), type, first / last second, first / last position, the EFHK landings / departures
(JSON [[t, kind, rwy, ga]]) and a light track: one point every TRACK_SEC s plus the last one, [t, lat, lon,
alt] delta-coded integers (1e-4 deg, 25 ft), zlib-compressed JSON.

Filled by an archive job (at the start and every hour): each finished UTC day of the replay recording is
copied once from its day file (its flight index, its events, the light tracks from its blocks), oldest
first, in one transaction per day; a flight that continues over midnight is joined to its row of the day
before. Rows older than the kept days are deleted once a day (incremental vacuum).

The search (search()) reads the log for the archived days and the replay day files for the rest (today),
joins the parts of one flight and marks the flights whose replay still exists (replay: true).
"""
import json
import os
import re
import sqlite3
import threading
import time
import zlib
from datetime import datetime, timezone

import replay as rp

TRACK_SEC = 30
VERSION = "1"
MAX_WORDS = 10
FREE_DAYS = 31              # an empty search (every flight) may cover at most this many days
MIN_CHARS = 3               # longer searches: each word needs this many characters other than *


def _day(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")


def _day0(day):
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())


# ---------------------------------------------------------------- light tracks
def encode_track(pts):
    """pts: [[t, lat, lon, alt]] -> bytes."""
    if not pts:
        return None
    b = {"v": 1, "t": rp._delta([int(p[0]) for p in pts]), "la": rp._delta([rp._q(p[1], 1e-4) for p in pts]),
         "lo": rp._delta([rp._q(p[2], 1e-4) for p in pts]), "al": rp._delta([rp._q(p[3], 25) for p in pts])}
    return zlib.compress(json.dumps(b, separators=(",", ":")).encode(), 6)


def decode_track(blob):
    if not blob:
        return []
    b = json.loads(zlib.decompress(blob))
    t, la, lo, al = (rp._undelta(b[k]) for k in ("t", "la", "lo", "al"))
    return [[t[i], round(la[i] * 1e-4, 4), round(lo[i] * 1e-4, 4), None if al[i] is None else al[i] * 25]
            for i in range(len(t)) if la[i] is not None and lo[i] is not None]


# ---------------------------------------------------------------- search words
class SearchError(ValueError):
    pass


def parse_words(q):
    """The search words (as the FILTER): ICAO24 codes, ranges (600000-6FFFFF), registrations (OH-LVA,
    also without the dash), callsigns; * = any characters. Returns [(kind, value...)]."""
    words = [w for w in re.split(r"[\s,;]+", (q or "").upper()) if w and w.strip("*")]
    if len(words) > MAX_WORDS:
        raise SearchError(f"At most {MAX_WORDS} search words at a time.")
    out = []
    for w in words:
        m = re.fullmatch(r"([0-9A-F]{6})-([0-9A-F]{6})", w)
        if m:
            out.append(("range", m.group(1), m.group(2)))
        elif "*" in w:
            out.append(("glob", re.sub(r"\*+", "*", w)))
        else:
            out.append(("eq", w, w.replace("-", "")))
    return out


def check_limits(words, t0, t1, keep_days):
    """The server's limits: an empty search covers at most FREE_DAYS days; a longer search needs real
    words (MIN_CHARS characters other than * in each)."""
    span = (t1 - t0) / 86400
    if span > keep_days + 1:
        raise SearchError(f"At most {keep_days} days at a time.")
    if span <= FREE_DAYS + 0.01:
        return
    if not words:
        raise SearchError(f"Every flight: at most {FREE_DAYS} days at a time. A longer search needs a "
                          "registration, ICAO24 or callsign.")
    for w in words:
        if w[0] == "glob" and len(w[1].replace("*", "")) < MIN_CHARS:
            raise SearchError(f"A search over {FREE_DAYS} days needs at least {MIN_CHARS} characters "
                              "besides * in each word (e.g. FIN*, OH-L*).")


def py_match(words):
    """A test for one flight dict (for the replay day files); None = every flight."""
    if not words:
        return None
    tests = []
    for w in words:
        if w[0] == "range":
            tests.append(lambda f, a=w[1], b=w[2]: re.fullmatch(r"[0-9A-F]{6}", f["icao"] or "") is not None and a <= f["icao"] <= b)
        elif w[0] == "glob":
            rx = re.compile("^" + ".*".join(re.escape(x) for x in w[1].split("*")) + "$")
            tests.append(lambda f, rx=rx: any(rx.match(v.upper()) for v in (f["icao"], f["cs"], f["reg"]) if v))
        else:
            tests.append(lambda f, a=w[1], nd=w[2]: a in (f["icao"], (f["cs"] or "").upper())
                         or (f["reg"] or "").upper().replace("-", "") == nd)
    return lambda f: any(t(f) for t in tests)


def sql_match(words):
    """(where, args) for the log's flights table."""
    if not words:
        return "1", []
    parts, args = [], []
    for w in words:
        if w[0] == "range":
            parts.append("(icao BETWEEN ? AND ?)"); args += [w[1], w[2]]
        elif w[0] == "glob":
            parts.append("(icao GLOB ? OR cs GLOB ? OR reg GLOB ?)"); args += [w[1]] * 3
        else:
            parts.append("(icao = ? OR cs = ? OR reg_n = ?)"); args += [w[1], w[1], w[2]]
    return "(" + " OR ".join(parts) + ")", args


def dedupe_ev(ev):
    """The EFHK movements of a flight with the same landing / departure recorded twice (before the fix in
    movements.py: an aircraft seen again after a gap in the reception) joined: the runway kept, the most
    go-arounds."""
    out = []
    for e in sorted(ev or [], key=lambda e: e[0]):
        p = next((x for x in out if x[1] == e[1] and abs(e[0] - x[0]) < 900), None)
        if p is None:
            out.append(list(e))
            continue
        if not p[2] and e[2]:
            p[0], p[2] = e[0], e[2]
        p[3] = max(p[3] or 0, e[3] or 0)
    return out


def _joinable(a_last, a_cs, b_first, b_cs):
    return 0 <= b_first - a_last <= rp.FLIGHT_GAP_SEC + 60 and (not a_cs or not b_cs or a_cs == b_cs)


# ---------------------------------------------------------------- the log
class FlightLog:
    def __init__(self, directory, recorder, days=731):
        self.dir = directory
        self.path = os.path.join(directory, "flightlog.db")
        self.rec = recorder                      # replay.ReplayRecorder
        self.days = max(31, int(days))
        self.lock = threading.Lock()
        self.archived = set()
        self.status = {"last_run": None, "archiving": None, "error": None, "added": 0}
        self.error = None
        try:
            os.makedirs(directory, exist_ok=True)
            c = self._conn()
            try:
                self.archived = {r[0] for r in c.execute("SELECT day FROM archived")}
            finally:
                c.close()
        except Exception as e:
            self.error = f"flight log: {e}"
            print(f"[flightlog] {self.error}", flush=True)

    def _conn(self):
        new = not os.path.exists(self.path)
        c = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        if new:
            c.execute("PRAGMA auto_vacuum = INCREMENTAL")          # before the first table
        c.execute("PRAGMA journal_mode = WAL")
        c.execute("PRAGMA synchronous = NORMAL")
        c.execute("CREATE TABLE IF NOT EXISTS flights (id INTEGER PRIMARY KEY, icao TEXT NOT NULL, cs TEXT, reg TEXT, "
                  "reg_n TEXT, typ TEXT, first INTEGER NOT NULL, last INTEGER NOT NULL, la0 REAL, lo0 REAL, la1 REAL, "
                  "lo1 REAL, ev TEXT, trk BLOB)")
        for col in ("last", "icao, last", "cs, last", "reg_n, last"):
            c.execute(f"CREATE INDEX IF NOT EXISTS fl_{col.replace(', ', '_')} ON flights ({col})")
        c.execute("CREATE TABLE IF NOT EXISTS archived (day TEXT PRIMARY KEY, n INTEGER, t REAL)")
        c.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
        c.execute("INSERT OR IGNORE INTO meta VALUES ('version', ?)", (VERSION,))
        c.commit()
        return c

    # ---- the job ----
    def start(self):
        threading.Thread(target=self._loop, name="flightlog", daemon=True).start()

    def _loop(self):
        time.sleep(45)                           # after the replay's own index backfill has started
        next_purge = 0
        while True:
            try:
                self.archive_pending()
                if time.time() >= next_purge:
                    self.purge()
                    next_purge = time.time() + 86400
                self.status["error"] = None
            except Exception as e:
                self.status["error"] = str(e)[:300]
                print(f"[flightlog] {e}", flush=True)
            self.status["last_run"] = time.time()
            time.sleep(3600)

    def _ready_days(self):
        """The finished days of the replay recording not archived yet whose flight index is complete."""
        today = _day(time.time())
        try:
            files = sorted(f[:10] for f in os.listdir(self.rec.dir) if f.endswith(".db") and len(f) == 13)
        except OSError:
            return []
        out = []
        for day in files:
            if day >= today or day in self.archived:
                continue
            c = self.rec._ro(day)
            if c is None:
                continue
            try:
                v = c.execute("SELECT v FROM meta WHERE k = 'flights_v'").fetchone()
            except sqlite3.Error:
                v = None
            finally:
                c.close()
            if v and v[0] == rp.FLIGHTS_V:
                out.append(day)
        return out

    def archive_pending(self):
        cutoff = _day(time.time() - self.days * 86400)
        for day in self._ready_days():
            if day < cutoff:
                continue
            self.status["archiving"] = day
            t = time.time()
            n = self.archive_day(day)
            self.status["added"] += n
            print(f"[flightlog] {day}: {n} flights ({time.time() - t:.0f} s)", flush=True)
        self.status["archiving"] = None

    def archive_day(self, day):
        """Copy one finished day of the replay recording into the log."""
        d0 = _day0(day)
        c = self.rec._ro(day)
        if c is None:
            return 0
        try:
            rows = c.execute("SELECT icao, cs, reg, typ, first, last, la0, lo0, la1, lo1 FROM flights").fetchall()
            evs = c.execute("SELECT t, kind, icao, rwy, ga FROM events WHERE kind IN ('arr', 'dep')").fetchall()
            # the flights of the day (rows split by a restart joined)
            rows.sort(key=lambda r: (r[0], r[4]))
            fl = []
            for icao, cs, reg, typ, first, last, la0, lo0, la1, lo1 in rows:
                f = fl[-1] if fl else None
                if f and f["icao"] == icao and (first <= f["last"] or _joinable(f["last"], f["cs"], first, cs)):
                    f["last"] = max(f["last"], last); f["cs"] = f["cs"] or cs
                    f["reg"] = reg or f["reg"]; f["typ"] = typ or f["typ"]
                    if la1 is not None:
                        f["la1"], f["lo1"] = la1, lo1
                    continue
                fl.append({"icao": icao, "cs": cs, "reg": reg, "typ": typ, "first": first, "last": last,
                           "la0": la0, "lo0": lo0, "la1": la1, "lo1": lo1, "ev": [], "pts": [], "lp": None})
            by_icao = {}
            for f in fl:
                by_icao.setdefault(f["icao"], []).append(f)
            for t, kind, icao, rwy, ga in evs:
                for f in by_icao.get(icao, []):
                    if f["first"] - 60 <= t <= f["last"] + 120:
                        f["ev"].append([round(t), kind, rwy, ga or 0]); break
            # light tracks from the blocks, minute by minute
            k = 0
            for minute, icao, blob in c.execute("SELECT minute, icao, data FROM blocks ORDER BY minute"):
                f = next((x for x in by_icao.get(icao, ()) if x["first"] <= minute <= x["last"]), None)
                if f is None:
                    continue
                for r in rp.decode_block(blob)["s"]:
                    if r[1] is None or r[2] is None:
                        continue
                    p = [minute + r[0], r[1], r[2], r[3]]
                    if not f["pts"] or p[0] - f["pts"][-1][0] >= TRACK_SEC:
                        f["pts"].append(p)
                    f["lp"] = p
                k += 1
                if k % 500 == 0:
                    time.sleep(0.01)             # leave the CPU to the radar
        finally:
            c.close()
        for f in fl:
            f["ev"] = dedupe_ev(f["ev"])
            if f["lp"] and (not f["pts"] or f["pts"][-1][0] != f["lp"][0]):
                f["pts"].append(f["lp"])
            f["last"] += 59                      # the end of its last minute
        with self.lock:
            c = self._conn()
            try:
                for f in fl:
                    prev = None
                    if f["first"] < d0 + rp.FLIGHT_GAP_SEC + 60:      # continues a flight of the day before?
                        prev = c.execute("SELECT id, cs, last, ev, trk FROM flights WHERE icao = ? AND last >= ? AND last < ? "
                                         "ORDER BY last DESC LIMIT 1", (f["icao"], d0 - rp.FLIGHT_GAP_SEC - 120, f["first"] + 60)).fetchone()
                        if prev and not _joinable(prev[2] - 59, prev[1], f["first"], f["cs"]):
                            prev = None
                    if prev:
                        pid, pcs, plast, pev, ptrk = prev
                        ev = (json.loads(pev) if pev else []) + f["ev"]
                        pts = decode_track(ptrk) + f["pts"]
                        c.execute("UPDATE flights SET last = ?, cs = COALESCE(cs, ?), reg = COALESCE(?, reg), reg_n = COALESCE(?, reg_n), "
                                  "typ = COALESCE(?, typ), la1 = COALESCE(?, la1), lo1 = COALESCE(?, lo1), ev = ?, trk = ? WHERE id = ?",
                                  (f["last"], f["cs"], f["reg"], (f["reg"] or "").upper().replace("-", "") or None, f["typ"],
                                   f["la1"], f["lo1"], json.dumps(ev) if ev else None, encode_track(pts), pid))
                    else:
                        c.execute("INSERT INTO flights (icao, cs, reg, reg_n, typ, first, last, la0, lo0, la1, lo1, ev, trk) "
                                  "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                  (f["icao"], f["cs"], f["reg"], (f["reg"] or "").upper().replace("-", "") or None, f["typ"],
                                   f["first"], f["last"], f["la0"], f["lo0"], f["la1"], f["lo1"],
                                   json.dumps(f["ev"]) if f["ev"] else None, encode_track(f["pts"])))
                c.execute("INSERT OR REPLACE INTO archived VALUES (?,?,?)", (day, len(fl), time.time()))
                c.commit()
            finally:
                c.close()
            self.archived.add(day)
        return len(fl)

    def purge(self):
        cut = time.time() - self.days * 86400
        with self.lock:
            c = self._conn()
            try:
                n = c.execute("DELETE FROM flights WHERE last < ?", (cut,)).rowcount
                c.execute("DELETE FROM archived WHERE day < ?", (_day(cut),))
                c.commit()
                c.execute("PRAGMA incremental_vacuum")
                c.commit()
            finally:
                c.close()
        if n:
            print(f"[flightlog] removed {n} flights older than {self.days} days", flush=True)
        self.archived = {d for d in self.archived if d >= _day(cut)}

    # ---- reading ----
    def _ro(self):
        if not os.path.exists(self.path):
            return None
        return sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=10)

    def search(self, q, t0, t1, limit=500, old_ok=True, only=None):
        """The flights between t0 and t1 matching q, newest first, at most `limit`. Raises SearchError for a
        search the limits refuse. old_ok False: only the last REPLAY_DAYS days (the access hook).
        only: a set of ICAO24 codes the flights must be among (a narrow set: no limit on the days)."""
        words = parse_words(q)
        note = None
        if not old_ok:
            lim = time.time() - self.rec.days * 86400
            if t0 < lim:
                t0, note = lim, f"only the last {self.rec.days} days"
        check_limits(words or ([("only",)] if only is not None else []), t0, t1, self.days)
        archived = {d for d in self.archived if _day0(d) + 86400 > t0 and _day0(d) <= t1}
        fl = []
        c = self._ro() if archived else None
        if c is not None:
            try:
                where, args = sql_match(words)
                for r in c.execute(f"SELECT id, icao, cs, reg, typ, first, last, la0, lo0, la1, lo1, ev, trk IS NOT NULL "
                                   f"FROM flights WHERE last >= ? AND first <= ? AND {where} ORDER BY first DESC"
                                   + ("" if only is not None else " LIMIT ?"),
                                   [int(t0), int(t1)] + args + ([] if only is not None else [limit + 1])):
                    if only is not None:
                        if r[1] not in only:
                            continue
                        if len(fl) > limit:
                            break
                    fl.append({"id": r[0], "icao": r[1], "cs": r[2], "reg": r[3], "type": r[4], "first": r[5], "last": r[6],
                               "la0": r[7], "lo0": r[8], "la1": r[9], "lo1": r[10], "ev": json.loads(r[11]) if r[11] else [],
                               "trk": bool(r[12])})
            finally:
                c.close()
        more = len(fl) > limit
        m = py_match(words)
        if only is not None:
            m = (lambda f, m=m: f["icao"] in only and m(f)) if m else (lambda f: f["icao"] in only)
        d = self.rec.flights(t0, t1, m, limit=limit, skip_days=archived)
        more = more or d["more"]
        fl += d["flights"]
        # the parts of one flight (a log row ending at midnight, today's part from the day file) joined
        fl.sort(key=lambda f: (f["icao"], f["first"]))
        out = []
        for f in fl:
            p = out[-1] if out else None
            if p and p["icao"] == f["icao"] and _joinable(p["last"] - 59, p["cs"], f["first"], f["cs"]):
                p["last"] = max(p["last"], f["last"]); p["cs"] = p["cs"] or f["cs"]
                p["reg"] = p["reg"] or f["reg"]; p["type"] = p["type"] or f["type"]
                p["la1"], p["lo1"] = f["la1"], f["lo1"]
                p["ev"] = (p.get("ev") or []) + (f.get("ev") or [])
                p["id"] = p.get("id") or f.get("id")
                p["joined"] = True
                continue
            out.append(dict(f))
        days_kept = self.rec.days
        for f in out:
            f["ev"] = dedupe_ev(f.get("ev"))
            f["replay"] = all(self.rec.has_day(_day(t)) for t in {f["first"], f["last"]})
            f.setdefault("trk", False)
            if f.pop("joined", False) and f.get("id") and not f["replay"]:
                f["trk"] = True
        out.sort(key=lambda f: f["first"], reverse=True)
        more = more or len(out) > limit
        return {"flights": out[:limit], "more": more, "pending": d["pending"], "note": note,
                "replay_days": days_kept, "log_days": self.days}

    def track(self, fid):
        c = self._ro()
        if c is None:
            return None
        try:
            r = c.execute("SELECT icao, first, last, trk FROM flights WHERE id = ?", (fid,)).fetchone()
        finally:
            c.close()
        if not r:
            return None
        return {"icao": r[0], "points": [p + [1] for p in decode_track(r[3])], "live": False, "until": r[2]}

    def info(self):
        """For STATUS -> DATA: the oldest day, flights, size, archiving."""
        out = {"days_kept": self.days, "flights": 0, "first": None, "bytes": 0, "archived_days": len(self.archived),
               "archiving": self.status["archiving"], "error": self.status["error"] or self.error,
               "last_run": self.status["last_run"]}
        try:
            out["bytes"] = sum(os.path.getsize(self.path + e) for e in ("", "-wal") if os.path.exists(self.path + e))
            c = self._ro()
            if c is not None:
                try:
                    n, first = c.execute("SELECT COUNT(*), MIN(first) FROM flights").fetchone()
                    out.update(flights=n, first=first)
                finally:
                    c.close()
        except Exception as e:
            out["error"] = str(e)[:200]
        return out
