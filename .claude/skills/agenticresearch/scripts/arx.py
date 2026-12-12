#!/usr/bin/env python3
"""agenticresearch helper: standard library only, Python 3.9+.

Subcommands
  init             create a run directory and brief.json
  render-overview  build overview.pdf, the uncited briefing on the main views
  position         record the view to argue (--view P2), or --balanced / --custom "..."
  split            assign sources/reserves to Reader A and Reader B
  probe            HTTP-probe every source + reserve URL -> probe.json; --auto settles clean runs without an agent
  fetch            download each source once into cache/<id>.txt (HTML or PDF text, archive fallback)
  stats            list a cached source's numeric sentences for the readers
  quotecheck       script check of cited quotes and figures against the cache -> quotecheck.json
  check            validate an agent's output before the next phase starts
  render           build the concise research brief (<slug>.pdf) and brief.md

Example
  arx.py init --topic "Should cities abolish parking minimums?" --words 800 --sources 6 --format op-ed --style harvard
"""

import argparse
import concurrent.futures
import datetime as dt
import glob
import html
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
FORMATS = ("op-ed", "article", "research-paper")
STYLES = ("apa", "mla", "chicago", "harvard", "ieee")
SOURCE_TYPES = ("peer-reviewed", "government", "report", "dataset", "news", "analysis", "opinion", "book", "other")
STANCES = ("supports", "challenges", "neutral", "mixed")
CLAIM_KINDS = ("statistic", "finding", "fact", "expert-view")
LINK_VERDICTS = ("live", "dead", "soft-404", "moved", "paywalled", "mismatch", "bot-blocked-but-live")
LINK_BAD = ("dead", "soft-404", "paywalled", "mismatch")
FORMAT_LABEL = {"op-ed": "Op-ed", "article": "Article", "research-paper": "Research paper"}


# ───────────────────────────── shared helpers ─────────────────────────────

def die(msg, code=2):
    print("error: " + msg, file=sys.stderr)
    sys.exit(code)


def load_json(path, required=True):
    path = Path(path)
    if not path.exists():
        if required:
            raise FileNotFoundError(str(path))
        return None
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def write_json(path, data):
    Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def slugify(text, max_words=8, max_len=60):
    words = re.findall(r"[a-z0-9]+", text.lower())
    slug = "-".join(words[:max_words])[:max_len].strip("-")
    return slug or "research"


def source_num(sid):
    m = re.match(r"^[SR](\d+)$", str(sid))
    return int(m.group(1)) if m else 10 ** 6


def as_list(value):
    return value if isinstance(value, list) else []


def text(value):
    return "" if value is None else str(value).strip()


# ───────────────────────────── init / split ─────────────────────────────

def cmd_init(a):
    if a.format not in FORMATS:
        die("--format must be one of " + ", ".join(FORMATS))
    style = a.style or ("apa" if a.format == "research-paper" else "chicago")
    if style not in STYLES:
        die("--style must be one of " + ", ".join(STYLES))
    words = max(300, min(15000, a.words))
    sources = max(3, min(40, a.sources))
    today = dt.date.today().isoformat()
    slug = slugify(a.topic)
    root = Path(a.root).expanduser().resolve()
    run_dir = root / (today + "-" + slug)
    k = 2
    while run_dir.exists():
        run_dir = root / ("%s-%s-%d" % (today, slug, k))
        k += 1
    run_dir.mkdir(parents=True)
    audience = a.audience or {
        "op-ed": "general readers of a major newspaper",
        "article": "curious general readers",
        "research-paper": "academic readers and reviewers in the field",
    }[a.format]
    brief = {
        "topic": a.topic.strip(),
        "format": a.format,
        "target_words": words,
        "source_count": sources,
        "citation_style": style,
        "audience": audience,
        "angle": a.angle or None,
        "position": None,
        "models": a.models,
        "created": today,
        "slug": slug,
        "run_dir": str(run_dir),
    }
    write_json(run_dir / "brief.json", brief)
    notes = []
    if words != a.words:
        notes.append("words clamped to %d" % words)
    if sources != a.sources:
        notes.append("sources clamped to %d" % sources)
    print(json.dumps({"run_dir": str(run_dir), "brief": brief, "notes": notes}, indent=2, ensure_ascii=False))


def cmd_split(a):
    run = Path(a.run_dir).resolve()
    data = load_json(run / "sources.json")
    ids = sorted((s.get("id") for s in as_list(data.get("sources"))), key=source_num)
    res = sorted((s.get("id") for s in as_list(data.get("reserves"))), key=source_num)
    out = {
        "A": {"sources": ids[0::2], "reserves": res[0::2]},
        "B": {"sources": ids[1::2], "reserves": res[1::2]},
    }
    print(json.dumps(out, indent=2))


# ───────────────────────────── probe ─────────────────────────────

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
SOFT404 = re.compile(
    r"(page (?:you (?:are|were) looking for|you requested)[^.]{0,40}(?:not|n.t) (?:be )?(?:found|exist|available)"
    r"|page not found|404 (?:error|not found)|error 404|not found \(404\)"
    r"|(?:we|i) (?:can.?t|cannot|couldn.?t|could not) (?:find|locate) (?:that|this|the) page"
    r"|this page (?:does not|doesn.?t|no longer) exist|no longer available|has been (?:removed|deleted|taken down)"
    r"|the requested (?:url|page|resource) was not found|nothing (?:was )?found here|sorry, that page)",
    re.I)
PARKED = re.compile(
    r"(this domain (?:name )?(?:is|may be) for sale|buy this domain|domain (?:is )?parked|parkingcrew|sedoparking"
    r"|hugedomains|dan\.com|afternic|this domain has expired|domain has been registered)", re.I)
LOGIN_URL = re.compile(r"(/login|/signin|/sign-in|/sso|/auth/|/subscribe|/paywall|/account/|captcha|/cdn-cgi/challenge)", re.I)
LOGIN_TEXT = re.compile(r"(subscribe to (?:continue|read)|sign in to (?:continue|read)|log in to (?:continue|read)"
                        r"|create a free account to|this content is for subscribers|verify you are human|are you a robot"
                        r"|enable javascript and cookies to continue|checking your browser)", re.I)


class _CountingRedirects(urllib.request.HTTPRedirectHandler):
    def __init__(self):
        self.count = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.count += 1
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _visible_text(raw):
    raw = re.sub(r"(?is)<(script|style|noscript|svg|template)\b.*?</\1>", " ", raw)
    raw = re.sub(r"(?s)<!--.*?-->", " ", raw)
    raw = re.sub(r"(?s)<[^>]+>", " ", raw)
    return re.sub(r"\s+", " ", html.unescape(raw)).strip()


def _reg_domain(host):
    parts = (host or "").lower().split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in ("co", "com", "ac", "gov", "org", "net", "edu"):
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


HONEST_UA = "agenticresearch-linkcheck/1.0 (research link checker; python-urllib)"


def probe_url(sid, url, timeout):
    """Probe with a browser UA; if the server refuses (401/403/429), retry once with an honest bot UA."""
    res = _probe_once(sid, url, timeout, UA)
    if res["status"] in (401, 403, 429, 999):
        alt = _probe_once(sid, url, timeout, HONEST_UA)
        if alt["status"] is not None and alt["status"] not in (401, 403, 429, 999):
            alt["signals"] = sorted(set(alt["signals"]) | {"ua-retry"})
            return alt
    return res


def _probe_once(sid, url, timeout, ua):
    res = {"id": sid, "url": url, "final_url": None, "status": None, "error": None, "redirects": 0,
           "content_type": None, "page_title": None, "signals": [], "suspect": False}
    if not re.match(r"^https?://", url or "", re.I):
        res["error"] = "not an http(s) URL"
        res["signals"].append("dns-or-connect-error")
        res["suspect"] = True
        return res
    counter = _CountingRedirects()
    opener = urllib.request.build_opener(counter)
    req = urllib.request.Request(url, headers={
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/pdf;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    })
    body = b""
    try:
        with opener.open(req, timeout=timeout) as r:
            res["status"] = r.status
            res["final_url"] = r.geturl()
            res["content_type"] = (r.headers.get("Content-Type") or "").split(";")[0].strip() or None
            body = r.read(400_000)
    except urllib.error.HTTPError as e:
        res["status"] = e.code
        res["final_url"] = e.geturl() if hasattr(e, "geturl") else url
        try:
            body = e.read(200_000)
        except Exception:
            body = b""
    except Exception as e:  # DNS, TLS, timeout, reset
        msg = str(getattr(e, "reason", e))
        res["error"] = msg[:200]
        res["signals"].append("timeout" if "timed out" in msg.lower() else "dns-or-connect-error")
    res["redirects"] = counter.count

    status = res["status"]
    if status is not None:
        if status in (401, 403, 429, 999):
            res["signals"].append("bot-blocked")
        elif 400 <= status < 500:
            res["signals"].append("http-4xx")
        elif status >= 500:
            res["signals"].append("http-5xx")

    ctype = res["content_type"] or ""
    if body and ("html" in ctype or not ctype):
        raw = body.decode("utf-8", "replace")
        m = re.search(r"(?is)<title[^>]*>(.*?)</title>", raw)
        if m:
            res["page_title"] = re.sub(r"\s+", " ", html.unescape(m.group(1))).strip()[:200]
        vis = _visible_text(raw)
        head = (res["page_title"] or "") + " " + vis[:3000]
        if status == 200 and (SOFT404.search(head) or re.search(r"\b404\b", res["page_title"] or "")):
            res["signals"].append("soft-404-text")
        if PARKED.search(head):
            res["signals"].append("parked-domain")
        if LOGIN_TEXT.search(head):
            res["signals"].append("login-or-paywall")
        if status == 200 and len(vis) < 600:
            res["signals"].append("tiny-page")

    final = res["final_url"] or url
    if final != url:
        o, f = urllib.parse.urlsplit(url), urllib.parse.urlsplit(final)
        if o.path.strip("/") and f.path.strip("/").lower() in ("", "index.html", "index.php", "home", "en", "en-us", "404"):
            res["signals"].append("redirected-to-root")
        if _reg_domain(o.hostname) != _reg_domain(f.hostname):
            res["signals"].append("redirected-off-domain")
        if LOGIN_URL.search(f.path + "?" + f.query) and not LOGIN_URL.search(o.path + "?" + o.query):
            res["signals"].append("login-or-paywall")
    res["signals"] = sorted(set(res["signals"]))
    res["suspect"] = bool(set(res["signals"]) - {"ua-retry"}) or status != 200
    return res


def wayback_available(url, timeout=15):
    """Return the closest Wayback Machine snapshot URL for url, or None."""
    api = "https://archive.org/wayback/available?url=" + urllib.parse.quote(url, safe="")
    try:
        req = urllib.request.Request(api, headers={"User-Agent": HONEST_UA})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            snap = (json.load(r).get("archived_snapshots") or {}).get("closest") or {}
        return snap.get("url") if snap.get("available") else None
    except Exception:
        return None


def auto_linkcheck(run, data, results):
    """Settle the link check without an agent when every source slot is clean.

    Bot-blocked slots (401/403/429) count as live when the Wayback Machine holds a snapshot.
    Returns the list of source IDs that still need the Link Checker agent.
    """
    by_id = {r["id"]: r for r in results}
    needs, rows = [], []
    for s in as_list(data.get("sources")):
        r = by_id.get(s["id"]) or {}
        verdict = "live"
        if r.get("suspect"):
            if set(r.get("signals") or []) == {"bot-blocked"} and wayback_available(s["url"]):
                verdict = "bot-blocked-but-live"
            else:
                needs.append(s["id"])
                continue
        rows.append({"id": s["id"], "url": s["url"], "verdict": verdict, "action": "kept",
                     "new_url": None, "replaced_with": None})
    if needs:
        return needs
    shutil.copyfile(run / "sources.json", run / "sources.scout.json")
    clean = {r["id"] for r in results if not r.get("suspect")}
    data["reserves"] = [x for x in as_list(data.get("reserves")) if x.get("id") in clean]
    write_json(run / "sources.json", data)
    write_json(run / "linkcheck.json", {"checked": dt.date.today().isoformat(), "auto": True, "results": rows})
    return []


def cmd_probe(a):
    run = Path(a.run_dir).resolve()
    data = load_json(run / "sources.json")
    items = [(s.get("id"), s.get("url")) for s in as_list(data.get("sources")) + as_list(data.get("reserves"))]
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda it: probe_url(it[0], it[1], a.timeout), items))
    results.sort(key=lambda r: (str(r["id"])[:1] != "S", source_num(r["id"])))
    write_json(run / "probe.json", {"probed": dt.datetime.now().isoformat(timespec="seconds"), "results": results})
    print("%-5s %-6s %-8s %s" % ("ID", "STATUS", "SUSPECT", "SIGNALS / URL"))
    for r in results:
        print("%-5s %-6s %-8s %s" % (r["id"], r["status"] or "—", "yes" if r["suspect"] else "", ", ".join(r["signals"]) or "ok"))
        print("      " + (r["url"] or "") + ("" if not r["final_url"] or r["final_url"] == r["url"] else "\n      → " + r["final_url"]))
        if r["page_title"]:
            print("      title: " + r["page_title"])
        if r["error"]:
            print("      error: " + r["error"])
    suspects = sum(1 for r in results if r["suspect"])
    print("\n%d URLs probed, %d suspect → %s" % (len(results), suspects, run / "probe.json"))
    if a.auto:
        needs = auto_linkcheck(run, data, results)
        if needs:
            print("AGENT NEEDED: " + ", ".join(needs))
        else:
            print("AUTO-PASS: every source slot is live; linkcheck.json written, no Link Checker agent needed")


# ───────────────────────────── fetch cache ─────────────────────────────

BLOCK_TAGS = r"p|div|br|li|ul|ol|h[1-6]|tr|table|section|article|blockquote|pre|figcaption|caption|dd|dt"


def html_to_paragraphs(raw):
    raw = re.sub(r"(?is)<(script|style|noscript|svg|template|nav|header|footer|aside|form|button)\b.*?</\1>", " ", raw)
    raw = re.sub(r"(?s)<!--.*?-->", " ", raw)
    raw = re.sub(r"(?i)<(?:/?(?:%s))\b[^>]*>" % BLOCK_TAGS, "\n", raw)
    raw = re.sub(r"(?i)</t[dh]>", " \t ", raw)
    raw = html.unescape(re.sub(r"(?s)<[^>]+>", " ", raw))
    paras = [re.sub(r"[ \t ]+", " ", p).strip() for p in raw.split("\n")]
    return [p for p in paras if len(p) > 1]


def text_to_paragraphs(raw):
    raw = raw.replace("\r", "").replace("­", "").replace("\f", "\n\n")
    raw = re.sub(r"(\w)-\n(\w)", r"\1\2", raw)
    out = []
    for block in re.split(r"\n\s*\n", raw):
        p = re.sub(r"\s+", " ", block).strip()
        if len(p) > 1:
            out.append(p)
    return out


def pdf_to_text(path):
    """Best-effort PDF text with whatever exists: pdftotext, pypdf, or macOS PDFKit."""
    if shutil.which("pdftotext"):
        r = subprocess.run(["pdftotext", "-enc", "UTF-8", str(path), "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120)
        if r.stdout.strip():
            return r.stdout.decode("utf-8", "replace")
    try:
        from pypdf import PdfReader
        return "\n\n".join((pg.extract_text() or "") for pg in PdfReader(str(path)).pages)
    except Exception:
        pass
    swift = SKILL_DIR / "scripts" / "pdftext.swift"
    if sys.platform == "darwin" and shutil.which("swift") and swift.exists():
        r = subprocess.run(["swift", str(swift), str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=240)
        if r.stdout.strip():
            return r.stdout.decode("utf-8", "replace")
    return ""


def _get(url, ua, timeout):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "text/html,application/pdf;q=0.9,*/*;q=0.8"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(25_000_000)
            return (body, (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()) if body else None
    except Exception:
        return None


def download(url, timeout):
    """GET url with a browser UA, then an honest UA, then the raw Wayback copy. Returns (bytes, ctype, via) or None."""
    for ua in (UA, HONEST_UA):
        got = _get(url, ua, timeout)
        if got:
            return got + ("direct",)
    snap = wayback_available(url)
    if snap:
        got = _get(re.sub(r"(/web/\d+)/", r"\1id_/", snap, count=1), HONEST_UA, timeout)
        if got:
            return got + ("archive",)
    return None


def fetch_one(run, s, timeout):
    sid, url = s.get("id"), s.get("url")
    cache = run / "cache"
    got = download(url, timeout)
    if not got:
        return {"id": sid, "ok": False, "reason": "download failed (direct and archive)"}
    body, ctype, via = got
    is_pdf = "pdf" in ctype or body[:5] == b"%PDF-"
    if is_pdf:
        pdf_path = cache / (sid + ".pdf")
        pdf_path.write_bytes(body)
        paras = text_to_paragraphs(pdf_to_text(pdf_path))
    else:
        paras = html_to_paragraphs(body.decode("utf-8", "replace"))
    text_out = "\n".join(paras)[:600_000]
    if len(text_out) < 400:
        return {"id": sid, "ok": False, "kind": "pdf" if is_pdf else "html", "via": via,
                "reason": "too little text extracted (%d chars)" % len(text_out)}
    (cache / (sid + ".txt")).write_text(text_out, encoding="utf-8")
    return {"id": sid, "ok": True, "kind": "pdf" if is_pdf else "html", "via": via,
            "paragraphs": text_out.count("\n") + 1, "chars": len(text_out), "path": str(cache / (sid + ".txt"))}


def cmd_fetch(a):
    run = Path(a.run_dir).resolve()
    (run / "cache").mkdir(exist_ok=True)
    data = load_json(run / "sources.json")
    items = as_list(data.get("sources")) + ([] if a.no_reserves else as_list(data.get("reserves")))
    if a.ids:
        want = set(a.ids.split(","))
        items = [s for s in items if s.get("id") in want]
    if a.url:
        if len(items) != 1:
            die("--url needs exactly one source in --ids", 2)
        items = [dict(items[0], url=a.url)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        rows = list(pool.map(lambda s: fetch_one(run, s, a.timeout), items))
    index = load_json(run / "cache" / "index.json", required=False) or {}
    index.update({r["id"]: r for r in rows})
    write_json(run / "cache" / "index.json", index)
    for r in rows:
        short = r["ok"] and r["kind"] == "html" and r["chars"] < 12000
        print("%-4s %s%s" % (r["id"], ("ok   %s via %s, %d paragraphs" % (r["kind"], r["via"], r["paragraphs"])) if r["ok"]
                             else "MISS " + r["reason"],
                             "  SHORT: may be a landing page; if the full document is elsewhere, re-run "
                             "fetch --ids %s --url <document url>" % r["id"] if short else ""))
    missing = [r["id"] for r in rows if not r["ok"]]
    print("\ncached %d/%d → %s%s" % (len(rows) - len(missing), len(rows), run / "cache",
                                     ("\nreaders must WebFetch: " + ", ".join(missing)) if missing else ""))


NUM_SENT = re.compile(r"\d")
STAT_HINT = re.compile(r"[%$€£]|\bpercent\b|\bper cent\b|\bmillion\b|\bbillion\b|\btrillion\b|\btimes\b|\bhalf\b|"
                       r"\b\d+ (?:in|out of) \d+\b|\b\d[\d,]{2,}\b|\b\d+\.\d+\b", re.I)


def cmd_stats(a):
    """Print the numbered sentences of a cached source: a compact menu for the readers."""
    run = Path(a.run_dir).resolve()
    path = run / "cache" / (a.source_id + ".txt")
    if not path.exists():
        die("no cache for %s; WebFetch it instead" % a.source_id, 1)
    seen, shown = set(), 0
    for n, para in enumerate(path.read_text(encoding="utf-8").split("\n"), 1):
        for sent in re.split(r"(?<=[.!?])\s+(?=[A-Z“\"(])", para):
            sent = sent.strip()
            if not (20 <= len(sent) <= 420) or not NUM_SENT.search(sent) or not STAT_HINT.search(sent):
                continue
            key = sent.lower()
            if key in seen:
                continue
            seen.add(key)
            print("P%d: %s" % (n, sent))
            shown += 1
            if shown >= a.limit:
                print("… (limit %d reached; grep the cache for more)" % a.limit)
                return


def norm(s):
    s = text(s).lower()
    for a_, b_ in (("‘", "'"), ("’", "'"), ("“", '"'), ("”", '"'), ("–", "-"), ("—", "-"),
                   ("−", "-"), (" ", " "), ("­", ""), ("ﬁ", "fi"), ("ﬂ", "fl")):
        s = s.replace(a_, b_)
    s = re.sub(r"(\w)- (\w)", r"\1\2", s)
    return re.sub(r"\s+", " ", s).strip()


def quote_found(quote, haystack):
    q = norm(quote).strip(" .\"'")
    if not q:
        return False
    if q in haystack:
        return True
    parts = [p.strip(" .\"'") for p in re.split(r"\.\.\.|…|\[[^\]]*\]", q) if len(p.split()) >= 3]
    pos = 0
    for p in parts:
        i = haystack.find(p, pos)
        if i < 0:
            return all(shingle_match(p_, haystack) or p_ in haystack for p_ in parts)
        pos = i + len(p)
    return bool(parts)


def shingle_match(q, haystack, n=5, need=0.8):
    """Tolerate page headers, line numbers or hyphenation spliced into a quote by PDF extraction:
    pass when 5-word runs found in the source cover most of the quote's words."""
    flat = lambda t: re.sub(r"[^\w ]", "", t.replace("-", ""))
    w, hay = flat(q).split(), flat(haystack)
    if len(w) < n + 2:
        return False
    covered = [False] * len(w)
    for i in range(len(w) - n + 1):
        if " ".join(w[i:i + n]) in hay:
            covered[i:i + n] = [True] * n
    return sum(covered) / len(w) >= need


def figure_digits(fig):
    return [d for d in re.findall(r"\d+(?:\.\d+)?", text(fig).replace(",", "")) if d not in ("0",)]


def cmd_quotecheck(a):
    """Deterministic first pass for the Verifier: is each cited quote verbatim in the cached source,
    and do the figure's digits appear in that quote? Writes quotecheck.json."""
    run = Path(a.run_dir).resolve()
    p = load_json(run / "points.json")
    ids = []
    for cid in _points_refs(p):
        if cid not in ids:
            ids.append(cid)
    claims = {}
    for r in ("A", "B"):
        d = load_json(run / ("notes-%s.json" % r), required=False) or {}
        for n in as_list(d.get("notes")):
            for c in as_list(n.get("claims")):
                claims[c.get("id")] = dict(c, source_id=n.get("source_id"))
    texts, out = {}, {"pass": [], "fail": [], "nocache": []}
    for cid in ids:
        c = claims.get(cid)
        if not c:
            continue
        sid = c["source_id"]
        if sid not in texts:
            f = run / "cache" / (sid + ".txt")
            texts[sid] = norm(f.read_text(encoding="utf-8")) if f.exists() else None
        hay = texts[sid]
        if hay is None:
            out["nocache"].append(cid)
            continue
        qn = norm(c.get("quote")).replace(",", "")
        digits_ok = all(dg in qn for dg in figure_digits(c.get("figure")))
        found = quote_found(c.get("quote"), hay)
        if found and digits_ok:
            out["pass"].append(cid)
        elif not found:
            out["fail"].append({"id": cid, "sid": sid, "why": "quote not found in cache"})
        else:
            out["fail"].append({"id": cid, "sid": sid, "why": "figure digits not in quote"})
    for sid in {f["sid"] for f in out["fail"]}:
        n_ok = sum(1 for cid in out["pass"] if claims[cid]["source_id"] == sid)
        n_bad = sum(1 for f in out["fail"] if f["sid"] == sid and f["why"].startswith("quote"))
        if n_bad >= 3 and n_bad > n_ok:
            for f in out["fail"]:
                if f["sid"] == sid and f["why"].startswith("quote"):
                    f["why"] = "cache likely holds a landing page, not the cited document: check the live page"
    for f in out["fail"]:
        f.pop("sid", None)
    write_json(run / "quotecheck.json", out)
    headline = [c for c in as_list(p.get("headline_stats")) if c in claims][:3]
    print("quotecheck: %d pass, %d fail, %d without cache → %s" % (len(out["pass"]), len(out["fail"]), len(out["nocache"]), run / "quotecheck.json"))
    print("verifier scope: %s" % ", ".join(sorted({f["id"] for f in out["fail"]} | set(out["nocache"]) | set(headline), key=lambda x: (source_num(x.split("-")[0]), x))))


# ───────────────────────────── check ─────────────────────────────

class Report:
    def __init__(self):
        self.errors, self.warnings = [], []

    def err(self, m):
        self.errors.append(m)

    def warn(self, m):
        self.warnings.append(m)


def _load(run, name, rep):
    try:
        return load_json(run / name)
    except FileNotFoundError:
        rep.err("%s is missing" % name)
    except json.JSONDecodeError as e:
        rep.err("%s is not valid JSON: %s" % (name, e))
    return None


def _check_source(s, rep, where, prefix):
    sid = s.get("id")
    if not re.match(r"^%s\d+$" % prefix, str(sid or "")):
        rep.err("%s: bad id %r (expected %s<n>)" % (where, sid, prefix))
    for k in ("title", "url", "publisher", "type", "stance"):
        if not text(s.get(k)):
            rep.err("%s %s: missing %s" % (where, sid, k))
    if s.get("url") and not re.match(r"^https?://", s["url"], re.I):
        rep.err("%s %s: url is not http(s): %s" % (where, sid, s["url"]))
    if s.get("type") and s["type"] not in SOURCE_TYPES:
        rep.warn("%s %s: unknown type %r" % (where, sid, s["type"]))
    if s.get("stance") and s["stance"] not in STANCES:
        rep.warn("%s %s: unknown stance %r" % (where, sid, s["stance"]))
    if not isinstance(s.get("authors", []), list):
        rep.err("%s %s: authors must be a list" % (where, sid))


def check_scout(run, brief, rep):
    data = _load(run, "sources.json", rep)
    if data is None:
        return
    srcs, res = as_list(data.get("sources")), as_list(data.get("reserves"))
    n = brief["source_count"]
    if not srcs:
        rep.err("sources.json has no sources")
        return
    if len(srcs) != n:
        rep.warn("sources.json has %d sources; brief asks for %d" % (len(srcs), n))
    ids = [s.get("id") for s in srcs]
    if sorted(ids, key=source_num) != ["S%d" % i for i in range(1, len(srcs) + 1)]:
        rep.err("source ids must be S1..S%d, got %s" % (len(srcs), ids))
    for s in srcs:
        _check_source(s, rep, "source", "S")
    for s in res:
        _check_source(s, rep, "reserve", "R")
    if len(res) < 2:
        rep.warn("only %d reserves; dead links may not be replaceable" % len(res))
    urls = [text(s.get("url")).rstrip("/").lower() for s in srcs + res]
    dupes = {u for u in urls if u and urls.count(u) > 1}
    if dupes:
        rep.err("duplicate URLs: %s" % ", ".join(sorted(dupes)))
    pubs = {text(s.get("publisher")).lower() for s in srcs}
    if len(pubs) < min(len(srcs), 5):
        rep.warn("only %d distinct publishers" % len(pubs))
    if not any(s.get("stance") in ("challenges", "mixed") for s in srcs):
        rep.warn("no source challenges the likely thesis")


def check_links(run, brief, rep):
    check_scout(run, brief, rep)
    lc = _load(run, "linkcheck.json", rep)
    data = load_json(run / "sources.json", required=False) or {}
    if lc is None:
        return
    if not (run / "probe.json").exists():
        rep.warn("probe.json missing: the deterministic probe was not run")
    if not (run / "sources.scout.json").exists():
        rep.warn("sources.scout.json missing: the original scout list was not preserved")
    results = {r.get("id"): r for r in as_list(lc.get("results"))}
    current = {s.get("id"): s for s in as_list(data.get("sources"))}
    for sid in current:
        r = results.get(sid)
        if not r:
            rep.err("linkcheck.json has no result for %s" % sid)
            continue
        if r.get("verdict") not in LINK_VERDICTS:
            rep.err("%s: unknown link verdict %r" % (sid, r.get("verdict")))
        if r.get("action") not in ("kept", "url-updated", "replaced"):
            rep.err("%s: unknown action %r" % (sid, r.get("action")))
        if r.get("verdict") in LINK_BAD and r.get("action") == "kept":
            rep.err("%s is %s but was kept; replace it or update its URL" % (sid, r.get("verdict")))
        if r.get("action") in ("replaced", "url-updated") and text(current[sid].get("url")) == text(r.get("url")):
            rep.err("%s marked %s but sources.json still has the original URL" % (sid, r.get("action")))
    # cross-check against the probe: a slot that still points at a hard-dead URL is an error
    probe = load_json(run / "probe.json", required=False) or {}
    hard = {p.get("url") for p in as_list(probe.get("results"))
            if p.get("status") in (404, 410) or "dns-or-connect-error" in as_list(p.get("signals"))}
    for sid, s in current.items():
        if s.get("url") in hard and results.get(sid, {}).get("verdict") not in ("bot-blocked-but-live", "live", "moved"):
            rep.err("%s still points at a URL the probe found dead: %s" % (sid, s.get("url")))


def _notes(run, rep):
    allnotes = []
    for r in ("A", "B"):
        d = _load(run, "notes-%s.json" % r, rep)
        if d is not None:
            for n in as_list(d.get("notes")):
                n["_reader"] = r
                allnotes.append(n)
    return allnotes


def check_overview(run, brief, rep):
    o = _load(run, "overview.json", rep)
    if o is None:
        return
    for k in ("question", "background", "perspectives"):
        if not o.get(k):
            rep.err("overview.json: missing %s" % k)
    views = as_list(o.get("perspectives"))
    if not 2 <= len(views) <= 5:
        rep.err("overview.json: needs 2-5 perspectives, has %d" % len(views))
    for i, v in enumerate(views, 1):
        if v.get("id") != "P%d" % i:
            rep.err("perspective %d: id must be P%d" % (i, i))
        for k in ("name", "holders", "summary"):
            if not text(v.get(k)):
                rep.err("%s: missing %s" % (v.get("id"), k))
        if len(text(v.get("name")).split()) > 6:
            rep.warn("%s: name should be 6 words or fewer" % v.get("id"))
        if not 2 <= len(as_list(v.get("arguments"))) <= 4:
            rep.warn("%s: should have 2-4 arguments" % v.get("id"))
    blob = json.dumps(o)
    if re.search(r"https?://|\[\d+\]|\(\w+,? \d{4}\)", blob):
        rep.err("overview.json must be uncited: remove URLs, [n] markers and (Author, year) citations")
    if len(text(o.get("background")).split()) > 160:
        rep.warn("background runs over 160 words")


def check_readers(run, brief, rep):
    data = _load(run, "sources.json", rep)
    notes = _notes(run, rep)
    if data is None or rep.errors:
        return
    ids = [s.get("id") for s in as_list(data.get("sources"))]
    seen, stats = {}, 0
    for n in notes:
        sid = n.get("source_id")
        if sid not in ids:
            rep.err("note for unknown source %r (reader %s)" % (sid, n["_reader"]))
            continue
        if sid in seen:
            rep.err("%s has notes from both readers" % sid)
        seen[sid] = n
        st = n.get("status")
        if st not in ("read", "replaced", "unreadable"):
            rep.err("%s: bad status %r" % (sid, st))
        if st == "replaced" and not isinstance(n.get("replacement"), dict):
            rep.err("%s: status replaced but no replacement object" % sid)
        claims = as_list(n.get("claims"))
        if st == "unreadable":
            rep.warn("%s is unreadable" % sid)
            continue
        if not claims:
            rep.err("%s has no claims" % sid)
        cids = set()
        for c in claims:
            cid = text(c.get("id"))
            if not re.match(r"^%s-C\d+$" % re.escape(sid), cid):
                rep.err("%s: claim id %r must look like %s-C<n>" % (sid, cid, sid))
            if cid in cids:
                rep.err("duplicate claim id %s" % cid)
            cids.add(cid)
            if not text(c.get("text")):
                rep.err("%s: empty claim text" % cid)
            if not text(c.get("quote")):
                rep.warn("%s: no verbatim quote (the verifier needs one)" % cid)
            if c.get("kind") and c["kind"] not in CLAIM_KINDS:
                rep.warn("%s: unknown kind %r" % (cid, c["kind"]))
            if c.get("kind") == "statistic":
                stats += 1
                if not text(c.get("figure")):
                    rep.warn("%s: statistic has no figure" % cid)
    missing = [i for i in ids if i not in seen]
    if missing:
        rep.err("no notes for: %s" % ", ".join(missing))
    if stats < len(ids):
        rep.warn("only %d statistics across %d sources" % (stats, len(ids)))


def _claim_ids(run):
    out = set()
    for r in ("A", "B"):
        d = load_json(run / ("notes-%s.json" % r), required=False) or {}
        for n in as_list(d.get("notes")):
            for c in as_list(n.get("claims")):
                out.add(c.get("id"))
    return out


def _points_refs(p):
    refs = list(as_list(p.get("headline_stats")))
    for x in as_list(p.get("points")) + as_list(p.get("pushback")):
        refs += as_list(x.get("stats"))
    return refs


def check_points(run, brief, rep):
    p = _load(run, "points.json", rep)
    if p is None:
        return
    pts = as_list(p.get("points"))
    if not 2 <= len(pts) <= 8:
        rep.err("points.json: needs 2-8 points, has %d" % len(pts))
    for i, x in enumerate(pts, 1):
        if not text(x.get("title")) or not text(x.get("overview")):
            rep.err("point %d: needs title and overview" % i)
        if len(text(x.get("overview")).split()) > 70:
            rep.warn("point %d: overview over 70 words; keep it short" % i)
        if not as_list(x.get("stats")):
            rep.warn("point %d cites no statistics" % i)
    if not as_list(p.get("headline_stats")):
        rep.err("points.json: headline_stats is empty")
    known = _claim_ids(run)
    bad = sorted({r for r in _points_refs(p) if r not in known})
    if bad:
        rep.err("points.json cites unknown claim ids: %s" % ", ".join(bad))


def check_verify(run, brief, rep):
    v = _load(run, "verify.json", rep)
    if v is None:
        return
    known = _claim_ids(run)
    for cid in as_list(v.get("drop")):
        if cid not in known:
            rep.err("verify.json drops unknown claim %r" % cid)
    fixes = v.get("fix") or {}
    if not isinstance(fixes, dict):
        rep.err("verify.json: fix must be an object")
        fixes = {}
    for cid, f in fixes.items():
        if cid not in known:
            rep.err("verify.json fixes unknown claim %r" % cid)
        if not isinstance(f, dict) or not text(f.get("text")):
            rep.err("verify.json fix for %s needs a text" % cid)
    extra = set(v) - {"checked", "drop", "fix"}
    if extra:
        rep.err("verify.json may only hold checked, drop and fix (found %s)" % ", ".join(sorted(extra)))
    p = load_json(run / "points.json", required=False) or {}
    dropped = set(as_list(v.get("drop")))
    for i, x in enumerate(as_list(p.get("points")), 1):
        ids = as_list(x.get("stats"))
        if ids and all(c in dropped for c in ids):
            rep.warn("point %d lost all of its statistics" % i)


STAGES = {
    "overview": [check_overview],
    "scout": [check_scout],
    "links": [check_links],
    "readers": [check_readers],
    "points": [check_points],
    "verify": [check_verify],
    "all": [check_links, check_readers, check_points, check_verify],
}


def cmd_check(a):
    run = Path(a.run_dir).resolve()
    brief = load_json(run / "brief.json")
    rep = Report()
    for fn in STAGES[a.stage]:
        fn(run, brief, rep)
    for w in rep.warnings:
        print("warning: " + w)
    for e in rep.errors:
        print("ERROR: " + e)
    if rep.errors:
        print("\n%s check FAILED: %d error(s), %d warning(s)" % (a.stage, len(rep.errors), len(rep.warnings)))
        sys.exit(1)
    print("%s check passed (%d warning(s))" % (a.stage, len(rep.warnings)))


# ───────────────────────────── citations ─────────────────────────────

ORG_HINTS = re.compile(
    r"\b(institute|university|college|department|agency|organi[sz]ation|association|council|foundation|cent(?:er|re)"
    r"|office|bureau|commission|committee|board|bank|ministry|society|administration|staff|editors|editorial|news|group"
    r"|program|programme|project|corporation|company|inc|llc|ltd|trust|fund|survey|service|national|international|federal"
    r"|world|united|press|media|times|post|journal|lab|laboratory|reuters|associated|panel|network|alliance|coalition)\b",
    re.I)
SUFFIXES = ("jr", "jr.", "sr", "sr.", "ii", "iii", "iv")
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]
MLA_MONTHS = ["Jan.", "Feb.", "Mar.", "Apr.", "May", "June", "July", "Aug.", "Sept.", "Oct.", "Nov.", "Dec."]
I0, I1 = "\x01", "\x02"  # italic markers, rendered as <em> or *…*


def ital(s):
    return I0 + s + I1 if s else ""


def is_org(name):
    parts = name.split()
    return len(parts) == 1 or bool(ORG_HINTS.search(name)) or name.isupper() or len(parts) > 4


def split_name(name):
    parts = name.replace(",", " ").split()
    suffix = ""
    if len(parts) > 2 and parts[-1].lower() in SUFFIXES:
        suffix = parts.pop()
    return " ".join(parts[:-1]), parts[-1], suffix


def initials(first):
    out = []
    for tok in first.split():
        segs = [p for p in tok.split("-") if p]
        out.append("-".join(p[0].upper() + "." for p in segs))
    return " ".join(out)


def parse_date(value):
    m = re.match(r"^(\d{4})(?:-(\d{1,2}))?(?:-(\d{1,2}))?", text(value))
    if not m:
        return None, None, None
    return int(m.group(1)), int(m.group(2)) if m.group(2) else None, int(m.group(3)) if m.group(3) else None


def end(s, p="."):
    s = s.rstrip()
    return s if not s or s[-1] in ".?!" else s + p


def quoted_title(t):
    """Title in double quotes with the period moved inside (Chicago/MLA)."""
    t = t.rstrip()
    return "\u201c" + (t if t and t[-1] in ".?!" else t + ".") + "\u201d"


def link_of(s, prefer_doi=True):
    doi = text(s.get("doi"))
    if doi and prefer_doi:
        doi = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", doi, flags=re.I)
        return "https://doi.org/" + doi
    return text(s.get("url"))


def apa_authors(authors):
    names = []
    for a in authors:
        if is_org(a):
            names.append(a)
        else:
            first, last, suf = split_name(a)
            names.append(last + ", " + initials(first) + (", " + suf if suf else ""))
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    if len(names) <= 20:
        return ", ".join(names[:-1]) + ", & " + names[-1]
    return ", ".join(names[:19]) + ", . . . " + names[-1]


def cite_apa(s):
    authors = as_list(s.get("authors"))
    y, m, d = parse_date(s.get("published"))
    if y and m and d and s.get("type") not in ("peer-reviewed", "book", "report", "dataset"):
        date = "%d, %s %d" % (y, MONTHS[m - 1], d)
    elif y and m and s.get("type") in ("news", "analysis", "opinion"):
        date = "%d, %s" % (y, MONTHS[m - 1])
    else:
        date = str(y) if y else "n.d."
    title, pub = text(s.get("title")), text(s.get("publisher"))
    venue = text(s.get("venue")) or pub
    standalone = s.get("type") in ("report", "government", "book", "dataset")
    who = apa_authors(authors)
    t = ital(end(title)) if standalone else end(title)
    if who:
        head = end(who) + " (" + date + "). " + t
    else:
        head = t + " (" + date + ")."
    if standalone:
        tail = "" if (len(authors) == 1 and authors[0] == pub) or not pub else " " + end(pub)
    else:
        tail = " " + ital(venue) + "." if venue else ""
    return head + tail + " " + link_of(s)


def name_first_last(a):
    if is_org(a):
        return a
    first, last, suf = split_name(a)
    return (first + " " + last).strip() + (", " + suf if suf else "")


def name_last_first(a):
    if is_org(a):
        return a
    first, last, suf = split_name(a)
    return last + (", " + first if first else "") + (", " + suf if suf else "")


def cite_mla(s):
    authors = as_list(s.get("authors"))
    if not authors:
        who = ""
    elif len(authors) == 1:
        who = name_last_first(authors[0])
    elif len(authors) == 2:
        who = name_last_first(authors[0]) + ", and " + name_first_last(authors[1])
    else:
        who = name_last_first(authors[0]) + ", et al"
    y, m, d = parse_date(s.get("published"))
    date = " ".join(x for x in (str(d) if d else "", MLA_MONTHS[m - 1] if m else "", str(y) if y else "") if x)
    title, pub = text(s.get("title")), text(s.get("publisher"))
    container = text(s.get("venue")) or pub
    standalone = s.get("type") in ("report", "government", "book", "dataset")
    url = re.sub(r"^https?://", "", link_of(s))
    today = dt.date.today()
    accessed = "Accessed %d %s %d." % (today.day, MLA_MONTHS[today.month - 1], today.year)
    parts = [end(who)] if who else []
    if standalone:
        parts.append(ital(end(title)))
        tail = [x for x in (pub, date, url) if x]
    else:
        parts.append(quoted_title(title))
        tail = [x for x in (ital(container) if container else "", date, url) if x]
    return " ".join(parts) + " " + end(", ".join(tail)) + " " + accessed


def cite_chicago(s):
    authors = as_list(s.get("authors"))
    if not authors:
        who = ""
    elif len(authors) == 1:
        who = name_last_first(authors[0])
    elif len(authors) <= 10:
        rest = [name_first_last(a) for a in authors[1:]]
        who = name_last_first(authors[0]) + (", " if len(rest) > 1 else ", and ") + (
            ", ".join(rest[:-1]) + ", and " + rest[-1] if len(rest) > 1 else rest[0])
    else:
        who = name_last_first(authors[0]) + ", " + ", ".join(name_first_last(a) for a in authors[1:7]) + ", et al"
    y, m, d = parse_date(s.get("published"))
    if y and m and d:
        date = "%s %d, %d" % (MONTHS[m - 1], d, y)
    elif y and m:
        date = "%s %d" % (MONTHS[m - 1], y)
    else:
        date = str(y) if y else "n.d."
    title, pub = text(s.get("title")), text(s.get("publisher"))
    container = text(s.get("venue")) or pub
    standalone = s.get("type") in ("report", "government", "book", "dataset")
    head = end(who) + " " if who else ""
    if standalone:
        body = ital(end(title)) + " " + ", ".join(x for x in (pub, date) if x) + "."
    else:
        body = quoted_title(title) + " " + (ital(container) + ", " if container else "") + date + "."
    return head + body + " " + end(link_of(s))


def accessed_long():
    today = dt.date.today()
    return "%d %s %d" % (today.day, MONTHS[today.month - 1], today.year)


def harvard_authors(authors):
    names = []
    for a in authors:
        if is_org(a):
            names.append(a)
        else:
            first, last, suf = split_name(a)
            names.append(last + ", " + initials(first).replace(" ", "") + (" " + suf if suf else ""))
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    if len(names) <= 3:
        return ", ".join(names[:-1]) + " and " + names[-1]
    return names[0] + " et al."


def cite_harvard(s):
    authors = as_list(s.get("authors"))
    y, _, _ = parse_date(s.get("published"))
    year = str(y) if y else "no date"
    title, pub = text(s.get("title")), text(s.get("publisher"))
    venue = text(s.get("venue")) or pub
    standalone = s.get("type") in ("report", "government", "book", "dataset")
    who = harvard_authors(authors) or (pub if standalone else "")
    head = (who + " " if who else "") + "(" + year + ") "
    if standalone:
        body = ital(title) + ". " + (end(pub) + " " if pub and pub != who else "")
    else:
        body = "‘" + title.rstrip(".") + "’, " + (ital(venue) + ". " if venue else "")
    link = link_of(s)
    tail = ("Available at: " + link + " (Accessed: " + accessed_long() + ").") if link else ""
    return (head + body + tail).strip()


IEEE_MONTHS = ["Jan.", "Feb.", "Mar.", "Apr.", "May", "Jun.", "Jul.", "Aug.", "Sep.", "Oct.", "Nov.", "Dec."]


def ieee_authors(authors):
    names = []
    for a in authors:
        if is_org(a):
            names.append(a)
        else:
            first, last, suf = split_name(a)
            names.append((initials(first) + " " + last).strip() + (" " + suf if suf else ""))
    if not names:
        return ""
    if len(names) > 6:
        return names[0] + " et al."
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return names[0] + " and " + names[1]
    return ", ".join(names[:-1]) + ", and " + names[-1]


def cite_ieee(s):
    authors = as_list(s.get("authors"))
    y, m, d = parse_date(s.get("published"))
    date = " ".join(x for x in (IEEE_MONTHS[m - 1] if m else "", (str(d) + ",") if (m and d) else "", str(y) if y else "") if x) or "n.d."
    title, pub = text(s.get("title")), text(s.get("publisher"))
    venue = text(s.get("venue")) or pub
    who = ieee_authors(authors)
    head = who + ", " if who else ""
    if s.get("type") == "book":
        body = ital(title) + ". " + (pub + ", " if pub else "") + date + "."
    elif s.get("type") in ("report", "government", "dataset"):
        body = "“" + title.rstrip(".") + ",” " + (pub + ", " if pub else "") + date + "."
    else:
        body = "“" + title.rstrip(".") + ",” " + (ital(venue) + ", " if venue else "") + date + "."
    link = link_of(s)
    return head + body + (" [Online]. Available: " + link if link else "")


CITERS = {"apa": cite_apa, "mla": cite_mla, "chicago": cite_chicago, "harvard": cite_harvard, "ieee": cite_ieee}


def sort_key(s):
    authors = as_list(s.get("authors"))
    if authors:
        a = authors[0]
        return (a if is_org(a) else split_name(a)[1]).lower()
    return re.sub(r"^(the|a|an)\s+", "", text(s.get("title")).lower())


def cite_html(c):
    return html.escape(c).replace(I0, "<em>").replace(I1, "</em>")


def cite_md(c):
    return c.replace(I0, "*").replace(I1, "*")


# ───────────────────────────── position ─────────────────────────────

def cmd_position(a):
    run = Path(a.run_dir).resolve()
    brief = load_json(run / "brief.json")
    ov = load_json(run / "overview.json")
    if a.balanced:
        brief["position"] = {"id": "balanced", "name": "All views, evenly", "summary": text(ov.get("question"))}
    elif a.custom:
        brief["position"] = {"id": "custom", "name": a.custom[:60], "summary": a.custom}
    else:
        view = next((v for v in as_list(ov.get("perspectives")) if v.get("id") == a.view), None)
        if not view:
            die("no perspective %r in overview.json" % a.view)
        brief["position"] = {"id": view["id"], "name": view["name"], "summary": view["summary"],
                             "arguments": as_list(view.get("arguments"))}
    write_json(run / "brief.json", brief)
    print(json.dumps(brief["position"], indent=2, ensure_ascii=False))


# ───────────────────────────── render: shared ─────────────────────────────

E = html.escape


def pretty_date(iso):
    try:
        d = dt.date.fromisoformat(iso)
    except (TypeError, ValueError):
        return text(iso)
    return "%s %d, %d" % (MONTHS[d.month - 1][:3], d.day, d.year)


def style_label(style):
    return {"apa": "APA", "mla": "MLA", "chicago": "Chicago", "harvard": "Harvard", "ieee": "IEEE"}.get(style, style)


def page(title, running_head, body, paper, offline):
    css = (SKILL_DIR / "assets" / "report.css").read_text(encoding="utf-8")
    page_css, rest = css.split("/* end @page */", 1)
    page_css = page_css.replace("var(--sans)", '"Inter", "Avenir Next", "Helvetica Neue", Arial, sans-serif')
    head = re.sub(r"\s+", " ", running_head)
    if len(head) > 80:
        head = head[:77].rstrip() + "…"
    css = (page_css + rest).replace("__PAGE_SIZE__", "A4" if paper == "a4" else "Letter").replace(
        "__RUNNING_HEAD__", '"%s"' % head.replace("\\", "\\\\").replace('"', '\\"'))
    fonts = ('<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
             '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700'
             '&family=Newsreader:ital,opsz,wght@0,6..72,400;0,6..72,500;0,6..72,600;1,6..72,400&display=block">')
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>%s</title>%s<style>%s</style></head><body>%s</body></html>'
            % (E(title), "" if offline else fonts, css, body))


def band(kicker, title, sub_label, sub, meta):
    return ('<header class="band"><div class="kicker"><span class="mark">A</span>%s</div><h1>%s</h1>%s<div class="meta">%s</div></header>'
            % (E(kicker), E(title),
               '<p class="sub"><span>%s</span>%s</p>' % (E(sub_label), E(sub)) if sub else "",
               " · ".join(E(x) for x in meta if x)))


def write_pdf(run, html_doc, stem, offline, no_pdf):
    html_path = run / (stem + ".html")
    html_path.write_text(html_doc, encoding="utf-8")
    pdf_path = run / (stem + ".pdf")
    if pdf_path.exists():
        pdf_path.unlink()
    engine = None if no_pdf else print_pdf(html_path, pdf_path, offline)
    if not engine and not no_pdf:
        print("note: no Chrome/Chromium/Edge/Brave or WeasyPrint found; open %s and Print → Save as PDF." % html_path, file=sys.stderr)
    return html_path, (pdf_path if engine else None), engine


# ───────────────────────────── render: overview ─────────────────────────────

def cmd_render_overview(a):
    run = Path(a.run_dir).resolve()
    rep = Report()
    b = load_json(run / "brief.json")
    check_overview(run, b, rep)
    for e in rep.errors:
        print("ERROR: " + e)
    if rep.errors and not a.force:
        die("fix the errors above before rendering (or pass --force)", 1)
    o = load_json(run / "overview.json")
    fmt = FORMAT_LABEL.get(b.get("format"), "Article")
    out = [band("Briefing · %s" % fmt, b["topic"], "The question", text(o.get("question")),
                ["Uncited overview", pretty_date(b["created"])])]
    out.append('<section><h2>Background</h2><p class="lede">%s</p>' % E(text(o.get("background"))))
    if as_list(o.get("stakes")):
        out.append('<ul class="stakes">%s</ul>' % "".join("<li>%s</li>" % E(text(x)) for x in o["stakes"]))
    out.append('</section><section><h2>The views</h2><div class="views">')
    for v in as_list(o.get("perspectives")):
        out.append('<article class="view"><div class="vid">%s</div><h3>%s</h3><p class="holders">%s</p><p class="vsum">%s</p>' % (
            E(text(v.get("id")).replace("P", "View ")), E(text(v.get("name"))), E(text(v.get("holders"))), E(text(v.get("summary")))))
        if as_list(v.get("arguments")):
            out.append('<ul class="args">%s</ul>' % "".join("<li>%s</li>" % E(text(x)) for x in v["arguments"]))
        if text(v.get("pressure_point")):
            out.append('<p class="pressure"><span>Pressure point</span>%s</p>' % E(v["pressure_point"]))
        out.append('</article>')
    out.append('</div></section>')
    if as_list(o.get("open_questions")):
        out.append('<section class="keep"><h2>Open questions</h2><ul class="plain">%s</ul></section>' % "".join(
            "<li>%s</li>" % E(text(x)) for x in o["open_questions"]))
    doc = page(b["topic"] + " · briefing", b["topic"], "\n".join(out), a.paper, a.offline)
    html_path, pdf_path, engine = write_pdf(run, doc, "overview", a.offline, a.no_pdf)
    print(json.dumps({"pdf": str(pdf_path) if pdf_path else None, "html": str(html_path), "pdf_engine": engine,
                      "perspectives": [{"id": v.get("id"), "name": v.get("name"), "summary": v.get("summary")}
                                       for v in as_list(o.get("perspectives"))]}, indent=2, ensure_ascii=False))


# ───────────────────────────── render: brief ─────────────────────────────

def build_model(run):
    brief = load_json(run / "brief.json")
    sources = {s["id"]: dict(s) for s in as_list(load_json(run / "sources.json").get("sources"))}
    points = load_json(run / "points.json")
    verify = load_json(run / "verify.json", required=False) or {}
    dropped = set(as_list(verify.get("drop")))
    fixes = verify.get("fix") or {}
    claims = {}
    for r in ("A", "B"):
        d = load_json(run / ("notes-%s.json" % r), required=False) or {}
        for n in as_list(d.get("notes")):
            sid = n.get("source_id")
            if sid in sources:
                if n.get("status") == "replaced" and isinstance(n.get("replacement"), dict):
                    rep = dict(n["replacement"])
                    rep["id"] = sid
                    sources[sid] = rep
                for k, v in (n.get("metadata_fixes") or {}).items():
                    if v not in (None, ""):
                        sources[sid][k] = v
            for c in as_list(n.get("claims")):
                cid = c.get("id")
                if cid in dropped:
                    continue
                c = dict(c, source_id=sid)
                f = fixes.get(cid)
                if isinstance(f, dict):
                    c["text"] = text(f.get("text")) or c.get("text")
                    c["figure"] = text(f.get("figure")) if "figure" in f else c.get("figure")
                claims[cid] = c
    return {"brief": brief, "sources": sources, "points": points, "claims": claims}


FIG_RE = re.compile(
    r"(?:[$€£]\s?)?\d[\d,]*(?:\.\d+)?\s?(?:%|percent|per cent|-fold|x\b|times\b|million\b|billion\b|trillion\b)?"
    r"|\b\d+ (?:in|out of) \d+\b", re.I)


def figure_of(c):
    if text(c.get("figure")):
        return text(c["figure"])
    for m in FIG_RE.finditer(text(c.get("text"))):
        tok = m.group(0).strip()
        bare = re.sub(r"[^\d.]", "", tok)
        if re.fullmatch(r"(19|20)\d\d", bare) and tok == bare:
            continue
        if len(bare) <= 1 and not re.search(r"[%$€£]|million|billion|in|out of", tok):
            continue
        return tok
    return ""


def ref(c):
    return '<sup class="ref">%d</sup>' % source_num(c["source_id"])


def stat_list(ids, claims):
    rows = []
    for cid in ids:
        c = claims.get(cid)
        if not c:
            continue
        fig = figure_of(c)
        rows.append('<li>%s<span>%s%s</span></li>' % (
            '<b class="fig">%s</b>' % E(fig) if fig else '<b class="fig dot">•</b>', E(text(c.get("text"))), ref(c)))
    return '<ul class="stats">%s</ul>' % "".join(rows) if rows else ""


def render_brief(m, paper, offline):
    b, p, claims, sources = m["brief"], m["points"], m["claims"], m["sources"]
    pos = b.get("position") or {}
    fmt = FORMAT_LABEL.get(b.get("format"), "Article")
    position = text(p.get("position")) or text(pos.get("summary"))
    out = [band("Research brief · %s" % fmt, b["topic"],
                "Position" if pos.get("id") not in (None, "balanced") else "Scope", position,
                ["~{:,} words".format(b["target_words"]), "%d sources" % len(sources), pretty_date(b["created"])])]

    tiles = [claims[c] for c in as_list(p.get("headline_stats")) if c in claims][:6]
    if tiles:
        out.append('<section><h2>Key numbers</h2><div class="tiles">')
        for c in tiles:
            fig = figure_of(c)
            size = "" if len(fig) <= 9 else (" mid" if len(fig) <= 16 else " long")
            out.append('<div class="tile"><div class="tfig%s">%s</div><div class="ttxt">%s%s</div></div>' % (
                size, E(fig or "—"), E(text(c.get("text"))), ref(c)))
        out.append('</div></section>')

    out.append('<section><h2>Points you can make</h2>')
    for i, x in enumerate(as_list(p.get("points")), 1):
        out.append('<article class="point"><div class="pn">%d</div><div><h3>%s</h3><p class="ov">%s</p>%s</div></article>' % (
            i, E(text(x.get("title"))), E(text(x.get("overview"))), stat_list(as_list(x.get("stats")), claims)))
    out.append('</section>')

    if as_list(p.get("pushback")):
        out.append('<section><h2>Pushback to expect</h2>')
        for x in p["pushback"]:
            out.append('<div class="push"><p class="obj">%s</p><p class="ans">%s</p>%s</div>' % (
                E(text(x.get("objection"))), E(text(x.get("answer"))), stat_list(as_list(x.get("stats")), claims)))
        out.append('</section>')

    cite = CITERS.get(b.get("citation_style"), cite_chicago)
    out.append('<section class="sources"><h2>Sources <span class="aside">%s</span></h2><ol class="bib">%s</ol></section>' % (
        E(style_label(b.get("citation_style"))),
        "".join('<li><span class="n">%d</span><span class="refx">%s</span></li>' % (source_num(s["id"]), cite_html(cite(s)))
                for s in sorted(sources.values(), key=lambda s: source_num(s.get("id"))))))
    return page(b["topic"] + " · research brief", b["topic"], "\n".join(out), paper, offline)


def render_brief_md(m):
    b, p, claims, sources = m["brief"], m["points"], m["claims"], m["sources"]
    cite = CITERS.get(b.get("citation_style"), cite_chicago)

    def stats(ids):
        rows = []
        for cid in ids:
            c = claims.get(cid)
            if c:
                fig = figure_of(c)
                rows.append("  - %s%s [%d]" % ("**%s** " % fig if fig else "", text(c.get("text")), source_num(c["source_id"])))
        return rows

    L = ["# " + b["topic"], ""]
    position = text(p.get("position")) or text((b.get("position") or {}).get("summary"))
    if position:
        L += ["**Position:** " + position, ""]
    L += ["## Key numbers", ""] + [s.replace("  - ", "- ", 1) for s in stats(as_list(p.get("headline_stats")))] + [""]
    L += ["## Points you can make", ""]
    for i, x in enumerate(as_list(p.get("points")), 1):
        L += ["### %d. %s" % (i, text(x.get("title"))), "", text(x.get("overview")), ""] + stats(as_list(x.get("stats"))) + [""]
    if as_list(p.get("pushback")):
        L += ["## Pushback to expect", ""]
        for x in p["pushback"]:
            L += ["- **%s** %s" % (text(x.get("objection")), text(x.get("answer")))] + stats(as_list(x.get("stats")))
        L.append("")
    L += ["## Sources (%s)" % style_label(b.get("citation_style")), ""]
    for s in sorted(sources.values(), key=lambda s: source_num(s.get("id"))):
        L.append("%d. %s" % (source_num(s["id"]), cite_md(cite(s))))
    return "\n".join(L) + "\n"


# ───────────────────────────── render: PDF ─────────────────────────────

def find_browser():
    env = os.environ.get("ARX_CHROME")
    if env and Path(env).exists():
        return env
    mac = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
           "/Applications/Chromium.app/Contents/MacOS/Chromium",
           "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
           "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
           "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary"]
    for p in mac + [os.path.expanduser("~") + p for p in mac]:
        if Path(p).exists():
            return p
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge",
                 "msedge", "brave-browser", "chrome"):
        p = shutil.which(name)
        if p:
            return p
    for p in glob.glob(r"C:\Program Files*\Google\Chrome\Application\chrome.exe") + \
            glob.glob(r"C:\Program Files*\Microsoft\Edge\Application\msedge.exe"):
        return p
    return None


def print_pdf(html_path, pdf_path, offline):
    browser = find_browser()
    if browser:
        with tempfile.TemporaryDirectory(prefix="arx-chrome-") as profile:
            cmd = [browser, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                   "--hide-scrollbars", "--no-pdf-header-footer", "--user-data-dir=" + profile,
                   "--virtual-time-budget=%d" % (2000 if offline else 15000),
                   "--print-to-pdf=" + str(pdf_path), html_path.resolve().as_uri()]
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                cmd.insert(1, "--no-sandbox")
            try:
                subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
            except subprocess.TimeoutExpired:
                pass
        if pdf_path.exists() and pdf_path.stat().st_size > 1000:
            return "chrome (%s)" % Path(browser).name
    try:
        from weasyprint import HTML
        HTML(filename=str(html_path)).write_pdf(str(pdf_path))
        return "weasyprint"
    except Exception:
        return None


def cmd_render(a):
    run = Path(a.run_dir).resolve()
    rep = Report()
    b = load_json(run / "brief.json")
    for fn in (check_readers, check_points):
        fn(run, b, rep)
    for e in rep.errors:
        print("ERROR: " + e)
    if rep.errors and not a.force:
        die("fix the errors above before rendering (or pass --force)", 1)
    m = build_model(run)
    slug = b.get("slug") or "research-brief"
    html_path, pdf_path, engine = write_pdf(run, render_brief(m, a.paper, a.offline), slug, a.offline, a.no_pdf)
    md_path = run / "brief.md"
    md_path.write_text(render_brief_md(m), encoding="utf-8")
    p = m["points"]
    used = {c for c in _points_refs(p) if c in m["claims"]}
    print(json.dumps({
        "pdf": str(pdf_path) if pdf_path else None,
        "pdf_engine": engine,
        "html": str(html_path),
        "markdown": str(md_path),
        "sources": len(m["sources"]),
        "points": len(as_list(p.get("points"))),
        "statistics_shown": len(used),
    }, indent=2, ensure_ascii=False))


# ───────────────────────────── CLI ─────────────────────────────

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create a run directory and brief.json")
    s.add_argument("--topic", required=True)
    s.add_argument("--words", type=int, required=True)
    s.add_argument("--sources", type=int, required=True)
    s.add_argument("--format", default="article", choices=FORMATS)
    s.add_argument("--style", choices=STYLES)
    s.add_argument("--audience")
    s.add_argument("--angle")
    s.add_argument("--models", default="opus", choices=("opus", "balanced"),
                   help="opus: every agent on Opus (default); balanced: routine agents on Sonnet")
    s.add_argument("--root", default="research", help="parent folder for runs (default ./research)")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("position", help="record the view the brief will argue (or --balanced)")
    s.add_argument("run_dir")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--view", help="perspective id from overview.json, e.g. P2")
    g.add_argument("--balanced", action="store_true", help="cover every view evenly (articles, papers)")
    g.add_argument("--custom", help="a position the user wrote themselves")
    s.set_defaults(fn=cmd_position)

    s = sub.add_parser("split", help="assign sources and reserves to Reader A / Reader B")
    s.add_argument("run_dir")
    s.set_defaults(fn=cmd_split)

    s = sub.add_parser("probe", help="HTTP-probe every source and reserve URL")
    s.add_argument("run_dir")
    s.add_argument("--timeout", type=float, default=20)
    s.add_argument("--auto", action="store_true", help="write linkcheck.json itself when every source slot is clean")
    s.set_defaults(fn=cmd_probe)

    s = sub.add_parser("fetch", help="download each source once into cache/<id>.txt for every later agent")
    s.add_argument("run_dir")
    s.add_argument("--ids", help="comma-separated ids to (re)fetch, e.g. S3,R1")
    s.add_argument("--no-reserves", action="store_true")
    s.add_argument("--url", help="cache this URL for the single --ids source (e.g. the report behind a landing page)")
    s.add_argument("--timeout", type=float, default=40)
    s.set_defaults(fn=cmd_fetch)

    s = sub.add_parser("stats", help="list the numeric sentences of a cached source (P<n> = paragraph)")
    s.add_argument("run_dir")
    s.add_argument("source_id")
    s.add_argument("--limit", type=int, default=120)
    s.set_defaults(fn=cmd_stats)

    s = sub.add_parser("quotecheck", help="script check: cited quotes verbatim in the cache, figures in quotes")
    s.add_argument("run_dir")
    s.set_defaults(fn=cmd_quotecheck)

    s = sub.add_parser("check", help="validate agent output for a pipeline stage")
    s.add_argument("run_dir")
    s.add_argument("--stage", required=True, choices=list(STAGES))
    s.set_defaults(fn=cmd_check)

    for name, fn, helptext in (("render-overview", cmd_render_overview, "build overview.pdf (the uncited briefing)"),
                               ("render", cmd_render, "build the research brief PDF and brief.md")):
        s = sub.add_parser(name, help=helptext)
        s.add_argument("run_dir")
        s.add_argument("--paper", default="letter", choices=("letter", "a4"))
        s.add_argument("--no-pdf", action="store_true", help="only write HTML (and Markdown)")
        s.add_argument("--offline", action="store_true", help="skip web fonts")
        s.add_argument("--force", action="store_true", help="render even if checks fail")
        s.set_defaults(fn=fn)

    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
