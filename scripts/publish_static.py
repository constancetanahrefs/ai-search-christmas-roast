#!/usr/bin/env python3
"""Publish reports to the public portal (public_site/): pre-render every page into the PUBLIC database.

For every submission (all ids by default; --max-id to cap) with a done snapshot, render the internal report pages via the
internal app (INTERNAL_BASE_URL, default http://127.0.0.1:8080/applications/ai_search_score) (stored snapshots only, no Ahrefs calls), strip internal bits, rewrite links to the
public routes (/report/<id>/...), pre-render drawer + full-answer payloads and raw-data downloads, and store
everything in the public DB (PUBLIC_DATABASE_URL). The public site never touches the internal DB.

Usage:
  python3 scripts/publish_static.py                 # (re)publish every submission with a done snapshot
  python3 scripts/publish_static.py --ids 3 7       # only these
  python3 scripts/publish_static.py --max-id 100    # only ids <= 100
  python3 scripts/publish_static.py --unpublish 12  # hide a report (rows kept; rerun re-publishes it)
  python3 scripts/publish_static.py --list
Rerun after any rescoring: it refreshes the copy from the latest done snapshot. Safe to rerun anytime.
"""
import argparse, hashlib, html as H, io, json, os, re, secrets, sys, zipfile, zlib
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qsl, urlencode, quote_plus

import psycopg2, requests
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv  # noqa: E402
load_dotenv()

BASE = os.environ.get("INTERNAL_BASE_URL", "http://127.0.0.1:8080/applications/ai_search_score")
SCHEMA = os.environ.get("PUBLIC_SCHEMA", "public")
SLUGS = ["share-of-voice", "recommended", "consistency", "branded-search", "technical", "ai-traffic", "web-mentions"]
PILLAR_TITLES = {"share-of-voice": "Share of voice", "recommended": "Recommended", "consistency": "Consistency",
                 "branded-search": "Branded search", "technical": "Technical readiness", "ai-traffic": "AI & direct visits",
                 "web-mentions": "Web mentions"}
DRAWER_KEYS = ["kind", "site", "platform", "label", "i", "ids", "q", "tag", "mode"]

DDL = f"""
CREATE TABLE IF NOT EXISTS pub_reports(id int PRIMARY KEY, brand text NOT NULL, domain text NOT NULL, pw_salt text NOT NULL,
  pw_hash text NOT NULL, published boolean NOT NULL DEFAULT false, country_label text NOT NULL DEFAULT '',
  grade text NOT NULL DEFAULT '', score int, data_date text NOT NULL DEFAULT '', published_at timestamptz, updated_at timestamptz DEFAULT now());
CREATE TABLE IF NOT EXISTS pub_pages(report_id int NOT NULL, slug text NOT NULL, html_z bytea NOT NULL, PRIMARY KEY(report_id, slug));
CREATE TABLE IF NOT EXISTS pub_files(report_id int NOT NULL, key text NOT NULL, filename text NOT NULL, mimetype text NOT NULL, content bytea NOT NULL, PRIMARY KEY(report_id, key));
CREATE TABLE IF NOT EXISTS pub_kv(report_id int NOT NULL, kind text NOT NULL, key text NOT NULL, payload_z bytea NOT NULL, PRIMARY KEY(report_id, kind, key));
CREATE TABLE IF NOT EXISTS pub_answers(report_id int NOT NULL, aid int NOT NULL, payload text NOT NULL, PRIMARY KEY(report_id, aid));
CREATE TABLE IF NOT EXISTS pub_rate(id bigserial PRIMARY KEY, ip_hash text NOT NULL, ts timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS pub_rate_ip_ts ON pub_rate(ip_hash, ts);
"""


def _dsn(url):
    """SQLAlchemy URL -> libpq DSN (drop the +psycopg2 driver suffix)."""
    return url.replace("postgresql+psycopg2://", "postgresql://")


S = requests.Session()
_LOCAL = None  # Flask test client when --in-process is used


class _Resp:
    """Minimal requests.Response look-alike for the in-process test client."""
    def __init__(self, r):
        self.status_code, self.content = r.status_code, r.data
        self.headers = dict(r.headers)

    @property
    def text(self):
        return self.content.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def get(path, **kw):
    """GET an internal-app page: in-process (Flask test client) or over HTTP with 5 tries."""
    import time
    if _LOCAL is not None:
        prefix = "/applications/ai_search_score"
        return _Resp(_LOCAL.get(prefix + path, query_string=kw.get("params")))
    r, err = None, None
    for attempt in range(5):
        try:
            r = S.get(BASE + path, timeout=300, **kw)
            if r.status_code < 500:
                return r
        except requests.RequestException as e:
            err = e
        time.sleep(5 * (attempt + 1))
    if r is None:
        raise RuntimeError(f"internal app unreachable at {BASE}: {err}")
    return r


def z(s):
    return zlib.compress(s.encode() if isinstance(s, str) else s, 6)


def pw_hash(salt, pw):
    return hashlib.sha256((salt + ":" + pw).encode()).hexdigest()


def clean_page(html, sid, brand, domain, country_label, data_date):
    """Take the report fragment + scripts out of the internal page; strip internal bits; rewrite links."""
    a = html.index('<div class="rp">')
    b = html.find('<details class="mt-3 text-caption')
    m = html.index("</main>")
    if b < 0 or b > m:
        b = m
    frag = html[a:b]
    tail = html[m:]
    ce = tail.find("if (window.parent === window)")
    scripts = tail[:ce] if ce > 0 else tail
    scripts = scripts[:scripts.rfind("<script>")] if ce > 0 else scripts
    scripts = scripts.replace("</main>", "")
    # replace internal top bar
    topbar = (f'<div class="rp-top"><span><b>{H.escape(brand)}</b> · {H.escape(domain)}</span>'
              f'<span>Country: {H.escape(country_label)}</span><span>Data as of {H.escape(data_date)}</span></div>')
    frag = re.sub(r'<div class="rp-top">.*?</div>', lambda _: topbar, frag, count=1, flags=re.S)
    frag = re.sub(r'\s*Internal preview[^<]*', "", frag)
    out = frag + scripts
    out = re.sub(r"/applications/ai_search_score/report/(\d+)", r"/report/\1", out)
    out = out.replace("INTERNAL PREVIEW", "")
    return out


def drawer_queries(frag):
    qs = set()
    for m in re.finditer(r'<a class="r-cnt"[^>]*>', frag):
        tag = H.unescape(m.group(0))
        pairs = []
        for k in DRAWER_KEYS:
            mm = re.search(r'\bdata-%s="([^"]*)"' % k, tag)
            if mm:
                pairs.append((k, mm.group(1)))
        if pairs:
            qs.add(urlencode(sorted(pairs)))
    m = re.search(r'<script type="application/json" id="qdata">(.*?)</script>', frag, re.S)
    if m:
        data = json.loads(m.group(1))
        for site in data.values():
            for g in ("recommended", "mentioned", "discouraged"):
                for c in (site.get(g) or {}).get("clusters", []):
                    qs.add(urlencode(sorted([("kind", "ids"), ("ids", ",".join(str(i) for i in c["ids"]))])))
    return qs


def export_one(sid, pg):
    """Fetch+clean everything for one submission. Returns dict or None."""
    r = get(f"/report/{sid}")
    if r.status_code != 200:
        return None
    pages_raw = {"overview": r.text}
    for slug in SLUGS:
        rr = get(f"/report/{sid}/{slug}")
        if rr.status_code != 200:
            raise RuntimeError(f"{sid}/{slug}: {rr.status_code}")
        pages_raw[slug] = rr.text
    top = re.search(r'<div class="rp-top"><span class="rp-prev">.*?</span><span><b>(.*?)</b> · (.*?)</span>', r.text, re.S)
    brand, domain = H.unescape(top.group(1)), H.unescape(top.group(2))
    cl = re.search(r"Country: ([^<·]*?) ·\s*([0-9]{1,2} \w+ \d{4})", r.text)
    country_label = H.unescape(cl.group(1)).strip() if cl else ""
    data_date = cl.group(2) if cl else ""
    pages = {k: clean_page(v, sid, brand, domain, country_label, data_date) for k, v in pages_raw.items()}
    # headline score / grade (for the portal index only; not shown publicly)
    gm = re.search(r'class="r-grade [^"]*">([^<]*)<', r.text)
    sm = re.search(r'<div class="r-ring[^"]*">.*?<b>(\d+)</b>', r.text, re.S)
    # drawers
    dq = set()
    for p in pages.values():
        dq |= drawer_queries(p)
    drawers = {}
    answers = {}
    for q in sorted(dq):
        d = get(f"/report/{sid}/drawer?{q}")
        d.raise_for_status()
        drawers[q] = d.text
    # full answers (data-id attributes -> ids; topic rows -> topic+site)
    ids, topics = set(), set()
    for p in pages.values():
        ids |= {int(x) for x in re.findall(r'\bdata-id="(\d+)"', p)}
        for m in re.finditer(r'<tr data-r="1" class="rawtopic" data-topic="([^"]*)" data-site="(\d+)"', p):
            topics.add((H.unescape(m.group(1)), int(m.group(2))))
    ids = sorted(ids)
    for i in range(0, len(ids), 150):
        batch = ids[i:i + 150]
        j = get(f"/report/{sid}/answers", params={"ids": ",".join(map(str, batch))}).json()
        for row in j["rows"]:
            answers[row["id"]] = row
    topic_ids = {}
    for t, s in sorted(topics):
        j = get(f"/report/{sid}/answers", params={"topic": t, "site": s}).json()
        topic_ids[urlencode(sorted([("site", s), ("topic", t)]))] = [row["id"] for row in j["rows"]]
        for row in j["rows"]:
            answers[row["id"]] = row
    # downloads
    tabs = set()
    for p in pages.values():
        for m in re.finditer(r"/report/\d+/export\.csv\?tab=([^\"'&]+)", p):
            tabs.add(m.group(1))
        mm = re.search(r'id="xldata"', p)
    # overview xldata is built from JS-rendered data; tab names come from the zip as a fallback check
    od = re.search(r'<script type="application/json" id="xldata">(.*?)</script>', pages["overview"], re.S)
    from urllib.parse import unquote_plus
    tabnames = {unquote_plus(t) for t in tabs}
    if od:
        tabnames |= set(json.loads(od.group(1)).keys())
    files = {}
    for t in sorted(tabnames):
        f = get(f"/report/{sid}/export.csv", params={"tab": t})
        if f.status_code == 200:
            fn = re.search(r'filename="([^"]+)"', f.headers.get("Content-Disposition", ""))
            files[f"export.csv?tab={t}"] = (fn.group(1) if fn else f"{t}.csv", "text/csv", f.content)
    for slug in SLUGS:
        f = get(f"/report/{sid}/{slug}/export.zip")
        if f.status_code == 200:
            fn = re.search(r'filename="([^"]+)"', f.headers.get("Content-Disposition", ""))
            files[f"{slug}/export.zip"] = (fn.group(1) if fn else f"{slug}.zip", "application/zip", f.content)
    f = get(f"/report/{sid}/export-all.zip")
    f.raise_for_status()
    fn = re.search(r'filename="([^"]+)"', f.headers.get("Content-Disposition", ""))
    files["export-all.zip"] = (fn.group(1) if fn else "raw-data.zip", "application/zip", f.content)
    return dict(sid=sid, brand=brand, domain=domain, country_label=country_label, data_date=data_date,
                grade=gm.group(1) if gm else "", score=int(sm.group(1)) if sm else None,
                pages=pages, drawers=drawers, answers=answers, topics=topic_ids, files=files)


def normalise_pw(domain):
    d = domain.strip().lower()
    d = re.sub(r"^[a-z][a-z0-9+.-]*://", "", d)
    d = re.split(r"[/?#]", d, 1)[0]
    d = re.sub(r"^www\.", "", d).rstrip("/")
    return d.replace(".", "-")


def store(conn, x, published=True):
    cur = conn.cursor()
    sid = x["sid"]
    for t in ("pub_pages", "pub_files", "pub_kv", "pub_answers"):
        cur.execute(f"DELETE FROM {t} WHERE report_id=%s", (sid,))
    salt = secrets.token_hex(8)
    cur.execute("""INSERT INTO pub_reports(id,brand,domain,pw_salt,pw_hash,published,country_label,grade,score,data_date,published_at,updated_at)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now(),now())
        ON CONFLICT(id) DO UPDATE SET brand=EXCLUDED.brand,domain=EXCLUDED.domain,pw_salt=EXCLUDED.pw_salt,pw_hash=EXCLUDED.pw_hash,
        published=EXCLUDED.published,country_label=EXCLUDED.country_label,grade=EXCLUDED.grade,score=EXCLUDED.score,
        data_date=EXCLUDED.data_date,updated_at=now(),
        published_at=COALESCE(pub_reports.published_at, now())""",
                (sid, x["brand"], x["domain"], salt, pw_hash(salt, normalise_pw(x["domain"])), published, x["country_label"],
                 x["grade"], x["score"], x["data_date"]))
    for slug, h in x["pages"].items():
        cur.execute("INSERT INTO pub_pages VALUES(%s,%s,%s)", (sid, slug, z(h)))
    for k, (fn, mt, c) in x["files"].items():
        cur.execute("INSERT INTO pub_files VALUES(%s,%s,%s,%s,%s)", (sid, k, fn, mt, c))
    for q, t in x["drawers"].items():
        cur.execute("INSERT INTO pub_kv VALUES(%s,'drawer',%s,%s)", (sid, q, z(t)))
    for q, ids in x["topics"].items():
        cur.execute("INSERT INTO pub_kv VALUES(%s,'topic',%s,%s)", (sid, q, z(json.dumps(ids))))
    for aid, row in x["answers"].items():
        row = {k: v for k, v in row.items() if k != "id"}
        cur.execute("INSERT INTO pub_answers VALUES(%s,%s,%s)", (sid, aid, json.dumps(row)))
    conn.commit()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", nargs="*", type=int)
    ap.add_argument("--max-id", type=int, default=10**9)
    ap.add_argument("--unpublish", nargs="*", type=int)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--in-process", action="store_true",
                    help="render pages with the internal app imported in this process (no running server needed)")
    a = ap.parse_args()
    if a.in_process:
        global _LOCAL
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from app import app as internal_app
        _LOCAL = internal_app.test_client()
        a.workers = 1  # the test client is not shared across threads
    pg = psycopg2.connect(_dsn(os.environ.get("PUBLIC_DATABASE_URL", "postgresql://localhost/ai_search_roast_public")))
    pg.autocommit = True
    c = pg.cursor()
    c.execute(f'SET search_path="{SCHEMA}",public')
    c.execute(DDL)
    pg.autocommit = False
    if a.list:
        c.execute("select id,domain,published,grade,score,data_date,updated_at from pub_reports order by id")
        for r in c.fetchall():
            print(r)
        return
    if a.unpublish:
        c.execute("update pub_reports set published=false where id=any(%s)", (a.unpublish,))
        pg.commit()
        print("unpublished", a.unpublish)
        return
    cs = psycopg2.connect(_dsn(os.environ.get("DATABASE_URL", "postgresql://localhost/ai_search_roast")))
    cc = cs.cursor()
    cc.execute("select distinct submission_id from ass_snapshots where status='done' order by 1")
    sids = [r[0] for r in cc.fetchall() if r[0] <= a.max_id]
    if a.ids:
        sids = [s for s in sids if s in a.ids]
    print("exporting", len(sids), "reports", flush=True)
    done = 0
    failed = []
    with ThreadPoolExecutor(a.workers) as ex:
        def safe(s):
            try:
                return export_one(s, pg)
            except Exception as e:  # noqa: BLE001
                print(f"  FAILED #{s}: {e}", flush=True)
                failed.append(s)
                return None
        for x in ex.map(safe, sids):
            if x is None:
                continue
            store(pg, x)
            done += 1
            print(f"  published #{x['sid']} {x['domain']} ({len(x['pages'])} pages, {len(x['files'])} files, {len(x['drawers'])} drawers, {len(x['answers'])} answers)", flush=True)
    print("done:", done, "failed:", failed)


if __name__ == "__main__":
    main()
