"""Pure helpers: domain normalisation, competitor extraction, CSV mapping."""
from __future__ import annotations

import csv
import io
import re
from datetime import datetime

GENERIC_TLDS = set("""com net org io co ai app dev info biz me us uk xyz online site shop store tech
cloud blog agency studio design media news live life world today space pro tv fm gg ly sh so to
email software systems solutions digital network group global team works zone club health care
dental law legal bio eco art fun page link top vip wiki one company services consulting ventures capital finance education academy community partners training energy fitness travel video photo plus run build tools codes ink earth gallery directory marketing management expert guru care""".split())
SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "edu", "or", "ne"}
URL_RE = re.compile(
    r"(?<![@\w.\-])((?:https?://)?(?:www\.)?(?:[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?\.)+([a-z]{2,24}))"
    r"(?::\d+)?((?:/[^\s,;)\]>\"'<]*)?)", re.I)
DOMAIN_RE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?\.)+[a-z]{2,24}$")


def tld_ok(tld: str) -> bool:
    tld = tld.lower()
    return len(tld) == 2 or tld in GENERIC_TLDS


def is_valid_domain(d: str) -> bool:
    return bool(d) and bool(DOMAIN_RE.match(d)) and tld_ok(d.rsplit(".", 1)[1])


def split_url(raw: str) -> tuple[str, str]:
    """-> (domain, path). Domain '' when it can't be read as a host."""
    s = (raw or "").strip().strip("\"'<>() ")
    s = re.sub(r"^[a-z][a-z0-9+.\-]*://", "", s, flags=re.I)
    m = re.match(r"^([^/?#\s]*)([^\s]*)", s)
    host, rest = (m.group(1), m.group(2)) if m else ("", "")
    host = host.split("@")[-1]
    host = re.sub(r":\d+$", "", host).lower().strip(".")
    host = re.sub(r"^www\.", "", host)
    path = re.split(r"[?#]", rest)[0].rstrip("/")
    if not is_valid_domain(host):
        # try to find a domain-looking token somewhere in the text
        for m2 in URL_RE.finditer(raw or ""):
            if tld_ok(m2.group(2)):
                d, p = split_url(m2.group(1) + m2.group(3))
                if d and d != m2.group(1).lower():
                    return d, p
                h = re.sub(r"^(https?://)?(www\.)?", "", m2.group(1).lower())
                if is_valid_domain(h):
                    return h, (m2.group(3) or "").split("?")[0].split("#")[0].rstrip("/")
        return "", ""
    return host, path


def portal_password(domain: str) -> str:
    return domain.replace(".", "-") if is_valid_domain(domain) else ""


def brand_from_domain(domain: str) -> str:
    parts = domain.split(".")
    if len(parts) >= 3 and parts[-2] in SECOND_LEVEL and len(parts[-1]) == 2:
        label = parts[-3]
    elif len(parts) >= 2:
        label = parts[-2]
    else:
        label = domain
    return label.replace("-", " ").replace("_", " ").title()


def extract_competitors(text: str, own_domain: str = "", limit: int | None = None) -> list[dict]:
    """Regex pass: domains in first-appearance order, deduped, own domain dropped."""
    out, seen = [], set()
    for m in URL_RE.finditer(text or ""):
        if not tld_ok(m.group(2)):
            continue
        d, _ = split_url(m.group(1))
        if not d or d in seen or d == own_domain:
            continue
        seen.add(d)
        out.append({"domain": d, "name": brand_from_domain(d), "raw_fragment": m.group(0)[:200]})
    return out[:limit] if limit else out


# ----- CSV -----------------------------------------------------------------
IGNORE_RE = re.compile(r"consent|content to shar|\bgeo\b|\baeo\b|additional|context|utm[_ ]|device|form[_ ]version|short[_ ]link|seconds", re.I)
KEYWORDS = {
    "competitors": ["competitor"],
    "site_url": ["website", "url", "domain", "site"],
    "submitted_at": ["submitted", "timestamp", "date"],
    "source_id": ["response id", "id"],
    "brand_name": ["brand", "company", "name"],
}


def read_table(data: bytes) -> tuple[list[str], list[list[str]]]:
    text = data.decode("utf-8-sig", errors="replace")
    first = text.split("\n", 1)[0]
    delim = "\t" if first.count("\t") > first.count(",") else (";" if first.count(";") > first.count(",") else ",")
    csv.field_size_limit(10_000_000)
    rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delim))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if not rows:
        return [], []
    return [h.strip() for h in rows[0]], rows[1:]


def _norm_h(h: str) -> str:
    return re.sub(r"[_\s]+", " ", h.lower()).strip()


def automap(headers: list[str]) -> dict:
    mapping: dict[str, str | None] = {k: None for k in KEYWORDS}
    used: set[str] = set()
    cands = [h for h in headers if h and not IGNORE_RE.search(h)]
    for field in ["competitors", "site_url", "submitted_at", "source_id", "brand_name"]:
        for kw in KEYWORDS[field]:
            hit = None
            for h in cands:
                if h in used:
                    continue
                n = _norm_h(h)
                if field == "brand_name" and ("competitor" in n or "website" in n):
                    continue
                if field == "site_url" and "competitor" in n:
                    continue
                if re.search(r"\b" + re.escape(kw), n):
                    hit = h
                    break
            if hit:
                mapping[field] = hit
                used.add(hit)
                break
    return mapping


def parse_dt(s: str):
    s = (s or "").strip()
    if not s:
        return None
    try:
        from dateutil import parser
        d = parser.parse(s)
        return d.replace(tzinfo=None) if d.tzinfo is None else d.astimezone(tz=None).replace(tzinfo=None)
    except Exception:
        return None


def build_rows(headers, data, mapping) -> list[dict]:
    idx = {f: (headers.index(h) if h in headers else None) for f, h in mapping.items() if h}
    def cell(r, f):
        i = idx.get(f)
        return r[i].strip() if i is not None and i < len(r) else ""
    out = []
    for n, r in enumerate(data, start=1):
        out.append({"row_no": n, "site_url": cell(r, "site_url")[:2000],
                    "competitors": cell(r, "competitors")[:8000],
                    "submitted_at": cell(r, "submitted_at")[:60],
                    "source_id": cell(r, "source_id")[:120],
                    "brand_name": cell(r, "brand_name")[:200]})
    return out


def parse_rows(raw_rows: list[dict], existing: dict[str, int] | None = None) -> list[dict]:
    """Normalise + dedupe (latest kept). `existing` = domain -> queue id (last 90 days)."""
    existing = existing or {}
    parsed = []
    for r in raw_rows:
        domain, path = split_url(r["site_url"])
        comps = extract_competitors(r["competitors"], domain)
        ts = parse_dt(r["submitted_at"])
        parsed.append({
            **r, "domain": domain, "path_note": path,
            "brand_suggested": r["brand_name"] or (brand_from_domain(domain) if domain else ""),
            "portal_password": portal_password(domain),
            "competitors_list": comps[:5], "alternatives": comps[5:],
            "needs_url_fix": not domain,
            "needs_competitors": len(comps) < 3,
            "has_path": bool(path),
            "ts": ts.isoformat() if ts else "",
            "duplicate_of_row": None,
            "already_in_queue_id": existing.get(domain) if domain else None,
        })
    groups: dict[str, list[dict]] = {}
    for p in parsed:
        if p["domain"]:
            groups.setdefault(p["domain"], []).append(p)
    for items in groups.values():
        if len(items) > 1:
            keep = max(items, key=lambda p: (p["ts"], p["row_no"]))
            for p in items:
                if p is not keep:
                    p["duplicate_of_row"] = keep["row_no"]
    return parsed
