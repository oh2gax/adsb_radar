"""snowtam.py - the runway conditions (SNOWTAM) of the IFR aerodromes of the Helsinki FIR.

Source (AIS Finland, open): the pre-flight information bulletin "AD 2 aerodromes, Helsinki FIR, IFR"
https://www.ais.fi/bulletins/efinen.htm (updated about hourly; 24 aerodromes, EFHK among them). Under each
aerodrome's heading come its NOTAMs and, when it has one, its SNOWTAM (the global reporting format):

    SNOWTAM
    EFHK
    11081150 04L 6/6/6 NR/NR/NR NR/NR/NR DRY/DRY/DRY        one line per runway: assessed MMDDhhmm, runway,
    11081142 04R 6/6/6 NR/NR/NR NR/NR/NR DRY/DRY/DRY        RWYCC per third, coverage % per third, depth mm
    RWY 04 CHEMICALLY TREATED. REMARK/ ...                  per third, contaminant per third (+ cleared width)
                                                            then the plain-language part

Checked every 30 min (a conditional request); every result that differs from the one before is kept
(data/snowtam/snowtam.db, not in git, SNOWTAM_KEEP_DAYS = 31), so a replay shows the SNOWTAM of its time:
at(t). Run by hand: python3 snowtam.py [--status]
"""
import hashlib, json, os, re, sqlite3, sys, threading, time, urllib.request
from datetime import datetime, timezone
from html import unescape

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DIR = os.environ.get("SNOWTAM_DIR", os.path.join(BASE_DIR, "data", "snowtam"))
DB = os.path.join(DIR, "snowtam.db")
URL = "https://www.ais.fi/bulletins/efinen.htm"
KEEP_DAYS = float(os.environ.get("SNOWTAM_KEEP_DAYS", "31"))
TIMEOUT = 60
UA = "adsb_radar (+https://radar.oh2gax.org)"

STATUS = {"checked": None, "error": None, "n": None, "aerodromes": None, "published": None}
_etag = {"v": None}
_lock = threading.Lock()

_RWY_RE = re.compile(r"^(\d{8}) (\d{2}[LRC]?) (\S+/\S+/\S+) (\S+/\S+/\S+) (\S+/\S+/\S+) (.+?)(?: (\d{2}))?$")


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    if _etag["v"]:
        req.add_header("If-None-Match", _etag["v"])
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            _etag["v"] = r.headers.get("ETag")
            return r.read().decode("latin-1")
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return None
        raise


def _lines(h):
    h = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</h\d>", "\n", h)
    h = re.sub(r"<[^>]+>", " ", h)
    h = unescape(h).replace("\xa0", " ")
    return [re.sub(r"\s+", " ", l).strip() for l in h.split("\n") if l.strip()]


def _epoch(mmddhhmm, now):
    """MMDDhhmm (UTC) of the year that puts it nearest to now."""
    mo, d, hh, mi = int(mmddhhmm[:2]), int(mmddhhmm[2:4]), int(mmddhhmm[4:6]), int(mmddhhmm[6:8])
    y = datetime.fromtimestamp(now, timezone.utc).year
    best = None
    for yy in (y - 1, y, y + 1):
        try:
            t = datetime(yy, mo, d, hh, mi, tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
        if best is None or abs(t - now) < abs(best - now):
            best = t
    return int(best) if best else None


def _thirds(s):
    return [None if x in ("NR", "") else x for x in s.split("/")]


def parse(html, now=None):
    """{aerodromes: [icao], names: {icao: name}, published: "…", snowtam: {icao: {...}}} of the bulletin."""
    now = now or time.time()
    head = re.search(r"Aerodromes:(.*?)Legend", re.sub(r"<[^>]+>", " ", html[:60000]), re.S)
    aerodromes = re.findall(r"\bEF[A-Z]{2}\b", head.group(1)) if head else []
    pub = re.search(r"Next update at APRX (\d{4}) UTC", html)
    out, names = {}, {}
    parts = re.split(r'<a name="(EF[A-Z]{2})"></a>', html)
    for i in range(1, len(parts), 2):
        icao, body = parts[i], parts[i + 1]
        m = re.match(r"\s*EF[A-Z]{2}\s*-\s*([^<]+)", body)
        if m:
            names[icao] = re.sub(r"\s+", " ", m.group(1)).strip()
        for t in re.finditer(r"<table\b", body):
            end = body.find("</table>", t.start())
            ls = _lines(body[t.start():end if end > 0 else len(body)])
            if not ls or ls[0] != "SNOWTAM":
                continue
            rest = ls[2:] if len(ls) > 1 and ls[1] == icao else ls[1:]
            rwys, rem = [], []
            for l in rest:
                r = _RWY_RE.match(l)
                if r and not rem:
                    rwys.append({"t": _epoch(r.group(1), now), "rwy": r.group(2), "cc": _thirds(r.group(3)),
                                 "cov": _thirds(r.group(4)), "depth": _thirds(r.group(5)), "cond": r.group(6),
                                 "width": int(r.group(7)) if r.group(7) else None})
                else:
                    rem.append(l)
            raw = "SNOWTAM " + icao + "\n" + "\n".join(rest)
            out[icao] = {"icao": icao, "rwys": rwys, "remarks": " ".join(rem) or None, "raw": raw,
                         "t": max((r["t"] for r in rwys if r["t"]), default=None),
                         "h": hashlib.sha1(raw.encode()).hexdigest()[:10]}
            break
    return {"aerodromes": aerodromes or sorted(names), "names": names, "snowtam": out,
            "next_update": pub.group(1) if pub else None}


def _db():
    os.makedirs(DIR, exist_ok=True)
    c = sqlite3.connect(DB, timeout=10)
    c.execute("CREATE TABLE IF NOT EXISTS snap (t INTEGER NOT NULL, hash TEXT NOT NULL, data TEXT NOT NULL)")
    c.execute("CREATE INDEX IF NOT EXISTS snap_t ON snap (t)")
    return c


def _store(d, now):
    data = json.dumps(d, separators=(",", ":"), sort_keys=True)
    h = hashlib.sha1(json.dumps(d["snowtam"], sort_keys=True).encode()).hexdigest()
    with _lock:
        c = _db()
        try:
            row = c.execute("SELECT hash FROM snap ORDER BY t DESC LIMIT 1").fetchone()
            changed = not row or row[0] != h
            if changed:
                c.execute("INSERT INTO snap VALUES (?,?,?)", (int(now), h, data))
            c.execute("DELETE FROM snap WHERE t < ? AND t < (SELECT MAX(t) FROM snap)", (int(now - KEEP_DAYS * 86400),))
            c.commit()
            return changed
        finally:
            c.close()


def update(log=None):
    """One check; returns a short message (STATUS has the details). A failed check keeps the last result."""
    now = time.time()
    try:
        html = _get(URL)
        if html is None:                                   # not modified
            STATUS.update(checked=now, error=None)
            return "not modified"
        d = parse(html, now)
        if not d["aerodromes"]:
            raise ValueError("no aerodromes in the bulletin (the page changed?)")
        ch = _store(d, now)
        STATUS.update(checked=now, error=None, n=len(d["snowtam"]), aerodromes=len(d["aerodromes"]),
                      published=d["next_update"])
        msg = f"{len(d['snowtam'])} of {len(d['aerodromes'])} aerodromes with a SNOWTAM" + (" (changed)" if ch else "")
    except Exception as e:
        STATUS.update(checked=now, error=str(e)[:200])
        msg = f"check failed: {e}"
    if log:
        log(f"[snowtam] {msg}")
    return msg


def at(t=None):
    """The bulletin's SNOWTAMs in force at t (default: the latest), with when that result was first seen:
    {t, aerodromes, names, snowtam, ...} or None."""
    with _lock:
        if not os.path.exists(DB):
            return None
        c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=10)
        try:
            row = (c.execute("SELECT t, data FROM snap WHERE t <= ? ORDER BY t DESC LIMIT 1", (int(t),)).fetchone()
                   if t is not None else c.execute("SELECT t, data FROM snap ORDER BY t DESC LIMIT 1").fetchone())
        finally:
            c.close()
    if not row:
        return None
    d = json.loads(row[1])
    d["since"] = row[0]
    return d


def last_change():
    d = at()
    return d["since"] if d else None


if __name__ == "__main__":
    if "--status" in sys.argv:
        d = at()
        print(json.dumps({k: d[k] for k in ("since", "next_update")} if d else None))
        for k, v in sorted((d or {}).get("snowtam", {}).items()):
            print(k, [(r["rwy"], "/".join(x or "NR" for x in r["cc"]), r["cond"]) for r in v["rwys"]])
    else:
        print(update(log=print))
