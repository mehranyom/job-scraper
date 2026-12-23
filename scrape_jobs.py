"""Scrape data science / data analyst / ML job postings in Milan into a CSV.

Uses python-jobspy to search the job boards from our job-hunt plan that it supports:
  - LinkedIn
  - Indeed (it.indeed.com)
  - Glassdoor (glassdoor.it)
  - Google Jobs (off by default, see below), which can also pick up postings from boards jobspy can't scrape
    directly, such as InfoJobs.it and company career pages

Not covered (jobspy has no scraper for them): InfoJobs.it (only via Google Jobs),
AlmaLaurea, the university job portal and company careers pages. Check those by hand.

Every run adds new postings to jobs.csv. Postings already in the file are kept, with
the date they were first seen, so you can sort by `first_seen` to find what's new.

Each posting gets three labels:
  level           internship / entry / mid-senior / unspecified (senior roles dropped)
  language        english / italian / mixed / unknown (from the title and description)
  years_required  the smallest "N years of experience" the description asks for

Usage:
    python scrape_jobs.py                     # last 3 days, all sites
    python scrape_jobs.py --hours-old 24      # only postings from the last 24 hours
    python scrape_jobs.py --entry-only        # keep only internships and entry-level
    python scrape_jobs.py --sites indeed glassdoor --results 50
    python scrape_jobs.py --linkedin-details 0  # faster, but weaker labels for LinkedIn
    python scrape_jobs.py --relabel           # no search: fill missing LinkedIn
                                              # descriptions and re-label jobs.csv

LinkedIn and Glassdoor block scripts that send too many requests (errors 429 and
403). The script searches one site at a time, pauses between searches, waits and
retries once when blocked, and then skips that site for the rest of the run.
LinkedIn descriptions are fetched slowly at the end, up to 40 per run.
"""

from __future__ import annotations

import argparse
import os
import fcntl
import subprocess
import random
import re
import sys
import time
from datetime import date
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
DEFAULT_OUT = HERE / "jobs.csv"
PROXY_FILE = HERE / "proxies.txt"

LOCATION = "Milan, Italy"
COUNTRY = "italy"
ALL_SITES = ["linkedin", "indeed", "glassdoor", "google"]
# Google Jobs is off by default: Google answers scripts with a consent or
# JavaScript-only page, so jobspy gets "no job data returned" from Europe.
DEFAULT_SITES = ["linkedin", "indeed", "glassdoor"]

# Pauses (seconds) to stay under the sites' rate limits.
PAUSE_BETWEEN_TERMS = (10, 20)
PAUSE_LINKEDIN_DETAIL = (4, 9)
BACKOFF_WHEN_BLOCKED = 90

# Search terms in English and Italian. Edit freely.
SEARCH_TERMS = [
    # Data / BI analyst
    "data analyst",
    "junior data analyst",
    "business intelligence analyst",
    "reporting analyst",
    "analista dati",
    "data analyst stage",
    "tirocinio data analyst",
    # Data / analytics engineer
    "data engineer",
    "junior data engineer",
    "analytics engineer",
    # Risk / quantitative analyst (banks and insurance)
    "risk analyst",
    "credit risk analyst",
    "quantitative analyst",
    "pricing analyst",
    "actuarial analyst",
    # Economic / research analyst
    "economic analyst",
    "economista",
    "research analyst",
    "research assistant economics",
    # Data & AI consultant, graduate programmes
    "data consultant",
    "junior consultant data analytics",
    "graduate program data",
    # Data scientist
    "data scientist",
    "junior data scientist",
    "data science intern",
    # Product / growth / marketing analyst
    "product analyst",
    "marketing analyst",
    "growth analyst",
    # Business analyst
    "business analyst",
]

# LinkedIn blocks after a few dozen requests, and separate searches mostly return
# the same postings. So LinkedIn gets a few combined OR searches instead: each
# results page is one request, and no request is wasted on repeats.
LINKEDIN_QUERIES = [
    '"data analyst" OR "business intelligence" OR "reporting analyst" OR "business analyst"',
    '"data engineer" OR "analytics engineer" OR "data scientist" OR "data science"',
    '"risk analyst" OR "credit risk" OR "quantitative analyst" OR "pricing analyst" OR "actuarial"',
    '"economic analyst" OR "research analyst" OR "economist" OR "data consultant"',
    '"product analyst" OR "marketing analyst" OR "growth analyst" OR "stage data" OR "tirocinio"',
]


def _words(pattern: str) -> re.Pattern:
    # Letter lookarounds instead of \b, so "AI Engineer_Senior" also matches.
    return re.compile(rf"(?<![a-z])(?:{pattern})(?![a-z])", re.IGNORECASE)


SENIOR_WORDS = _words(
    r"senior|sr\.?|lead|principal|head|director|manager|staff|expert|architect|"
    r"esperto|responsabile"
)
INTERN_WORDS = _words(
    r"i?intern|internship|interns|stage|stagista|tirocinio|tirocinante|trainee|"
    r"working student"
)
ENTRY_WORDS = _words(
    r"junior|jr\.?|graduate|new grad|neolaureat[oaie]|entry[- ]level|apprendist[ae]|"
    r"apprenticeship|academy|school|associate|analyst i|engineer i"
)
# Phrases in a description that mean a role is open to new graduates.
ENTRY_DESC = _words(
    r"recent graduates?|new graduates?|neolaureat[oaie]|entry[- ]level|no experience|"
    r"prima esperienza|0\s*-\s*[12] (?:years|anni)|graduate program(?:me)?|apprendistato|"
    r"tirocinio extracurricolare|stage extracurricolare"
)

# Titles must mention at least one of these to be kept (filters out unrelated
# results that the boards return for broad terms).
RELEVANT_WORDS = re.compile(
    r"data|machine learning|\bml\b|\bai\b|analyst|analista|analytics|scien|"
    r"statistic|econom|quant|business intelligence|\bbi\b|insight|research|"
    r"risk|rischi|credit|pricing|actuar|attuari|reporting|controlling",
    re.IGNORECASE,
)

# Common short words used to tell Italian from English text.
IT_WORDS = set(
    "il lo la gli le di del della dei delle che per con una uno sono nel nella "
    "alla dalla sul sulla anche come più nostro nostra nostri esperienza "
    "conoscenza lavoro azienda ricerca offriamo requisiti candidato sede "
    "laurea ottima buona capacità competenze tempo pieno è ed".split()
)
EN_WORDS = set(
    "the and of to with for our you your we are is in on will be an this that "
    "from experience knowledge team work skills join role requirements degree "
    "strong ability candidate what who about".split()
)
IT_TITLE = re.compile(
    r"analista|tirocinio|stagista|neolaureat|addett|impiegat|responsabile|"
    r"sviluppatore|ingegnere|settore|percorso|credito|dati\b",
    re.IGNORECASE,
)

YEARS_RE = re.compile(
    r"(\d{1,2})\s*\+?\s*(?:-\s*\d{1,2}\s*)?(?:years?|yrs|anni|anno)\b"
    r"(?:\s+\S+){0,4}?\s+(?:experience|esperienza)",
    re.IGNORECASE,
)

COLUMNS = [
    "first_seen", "level", "language", "years_required", "site", "title", "company",
    "location", "date_posted", "job_type", "job_level", "is_remote", "min_amount", "max_amount",
    "currency", "interval", "job_url", "job_url_direct", "search_term", "description",
]


def text(value) -> str:
    return "" if value is None or (isinstance(value, float) and pd.isna(value)) else str(value)


def flatten_location(value) -> str:
    if isinstance(value, dict):
        parts = [value.get("city"), value.get("state"), value.get("country")]
        return ", ".join(str(p) for p in parts if p)
    return text(value)


def flatten_list(value) -> str:
    if isinstance(value, (list, tuple)):
        return ", ".join(str(getattr(v, "value", v)) for v in value)
    return text(value)


def detect_language(title: str, description: str) -> str:
    words = re.findall(r"[a-zàèéìòù]+", f"{title} {description}".lower())
    it = sum(w in IT_WORDS for w in words)
    en = sum(w in EN_WORDS for w in words)
    if it + en >= 8:
        if it >= 1.5 * en:
            return "italian"
        if en >= 1.5 * it:
            return "english"
        return "mixed"
    # No description: guess from the title. Italian titles usually give
    # themselves away; English titles are common in Italian postings too.
    if IT_TITLE.search(title):
        return "italian"
    return "unknown"


def detect_level(title: str, job_type: str, job_level: str, description: str) -> str:
    # job_level is LinkedIn's own "Seniority level" field, when we have it.
    job_level = job_level.lower()
    if INTERN_WORDS.search(title) or "internship" in job_type or job_level == "internship":
        return "internship"
    if SENIOR_WORDS.search(title) or job_level in ("director", "executive"):
        return "senior"
    if ENTRY_WORDS.search(title) or ENTRY_DESC.search(description) or job_level in ("entry level", "associate"):
        return "entry"
    if job_level == "mid-senior level":
        return "mid-senior"
    return "unspecified"


def years_required(description: str) -> str:
    years = [int(m.group(1)) for m in YEARS_RE.finditer(description)]
    years = [y for y in years if 0 < y <= 15]
    return str(min(years)) if years else ""


def label(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    title = df["title"].map(text)
    desc = df["description"].map(text)
    jtype = df["job_type"].map(text)
    jlevel = df["job_level"].map(text)
    df["level"] = [detect_level(t, j, lv, d) for t, j, lv, d in zip(title, jtype, jlevel, desc)]
    df["language"] = [detect_language(t, d) for t, d in zip(title, desc)]
    df["years_required"] = desc.map(years_required)
    return df


PROXIES: list[str] = []
PROXY_SITES: list[str] = ["linkedin"]


def load_proxies(path: Path) -> list[str]:
    """One proxy per line, like user:password@host:port. Lines starting with # are skipped.
    The PROXIES environment variable (same format) is used instead when it's set."""
    raw = os.environ.get("PROXIES") or (path.read_text() if path.exists() else "")
    lines = [ln.strip() for ln in raw.splitlines()]
    return [ln for ln in lines if ln and not ln.startswith("#")]


def proxy_dict() -> dict[str, str] | None:
    if not PROXIES:
        return None
    proxy = random.choice(PROXIES)
    if proxy in ("localhost", "http://localhost"):
        return None  # your own connection
    if "://" not in proxy:
        proxy = "http://" + proxy
    return {"http": proxy, "https": proxy}


def pause_between_terms() -> tuple[float, float]:
    # With proxies every request comes from another address, so short pauses are fine.
    return (3, 6) if PROXIES else PAUSE_BETWEEN_TERMS


PROXY_RETRIES = 6


def patch_jobspy_retries() -> None:
    """With a rotating proxy, a 429 only means that one address was flagged: the next
    request goes out from another address. So retry each blocked request a few times
    right away instead of giving up on the whole search."""
    from jobspy import util

    if getattr(util.RotatingProxySession, "_retry_patched", False):
        return
    original = util.RotatingProxySession.request

    def request(self, *args, **kwargs):
        response = original(self, *args, **kwargs)
        tries = 1
        while (self.proxy_cycle and tries < PROXY_RETRIES
               and getattr(response, "status_code", 200) in (403, 429)):
            time.sleep(random.uniform(1, 3))
            response = original(self, *args, **kwargs)
            tries += 1
        return response

    util.RotatingProxySession.request = request
    util.RotatingProxySession._retry_patched = True


def is_block(error: str) -> bool:
    return bool(re.search(r"\b(403|429)\b|blocked", error))


def scrape_site(site: str, term: str, args, results: int | None = None) -> tuple[pd.DataFrame, str]:
    """One search on one site. Returns the postings and the error text, if any."""
    from jobspy import scrape_jobs

    patch_jobspy_retries()
    kwargs = dict(
        site_name=[site],
        search_term=term,
        location=LOCATION,
        distance=args.distance,
        results_wanted=results or args.results,
        hours_old=args.hours_old,
        country_indeed=COUNTRY,
        # Indeed always includes descriptions, and Glassdoor needs only one extra
        # request per 25 jobs. LinkedIn needs one request per job, which gets us
        # blocked, so its descriptions are fetched slowly afterwards instead.
        fetch_description=site != "linkedin",
        verbose=0,
        # Proxies cost per GB, so by default only LinkedIn (the site that blocks) uses them.
        proxies=(PROXIES or None) if site in PROXY_SITES else None,
    )
    if site == "google":
        days = max(1, round(args.hours_old / 24))
        since = "since yesterday" if days <= 1 else f"in the last {days} days"
        kwargs["google_search_term"] = f"{term} jobs near Milan, Italy {since}"

    df = scrape_jobs(**kwargs)
    error = text((df.attrs.get("errors") or {}).get(site))
    df["search_term"] = term
    return df, error


def search_with_retry(site: str, term: str, args, results: int | None = None):
    """One search; when blocked, wait and retry once. Returns (postings, blocked)."""
    for attempt in (1, 2):
        try:
            df, error = scrape_site(site, term, args, results)
        except Exception as exc:  # one failing search shouldn't stop the run
            df, error = pd.DataFrame(), str(exc)
        if not (error and is_block(error) and attempt == 1):
            break
        print(f"    {site}: blocked, waiting {BACKOFF_WHEN_BLOCKED}s and retrying once")
        time.sleep(BACKOFF_WHEN_BLOCKED)
    blocked = bool(error and is_block(error))
    if blocked:
        print(f"    ! {site}: still blocked, skipping it for the rest of this run",
              file=sys.stderr)
    elif error:
        print(f"    ! {site}: {error}", file=sys.stderr)
    print(f"    {site}: {len(df)} postings")
    return df, blocked


def scrape_all(sites: list[str], args) -> list[pd.DataFrame]:
    frames = []
    # LinkedIn first, while the connection is fresh.
    if "linkedin" in sites:
        for i, query in enumerate(LINKEDIN_QUERIES, 1):
            print(f"[LinkedIn {i}/{len(LINKEDIN_QUERIES)}] {query}")
            df, blocked = search_with_retry("linkedin", query, args, args.linkedin_results)
            if not df.empty:
                frames.append(df)
            if blocked:
                break
            if i < len(LINKEDIN_QUERIES):
                time.sleep(random.uniform(*pause_between_terms()))

    others = [s for s in sites if s != "linkedin"]
    given_up = set()
    for i, term in enumerate(SEARCH_TERMS, 1):
        if not others or len(given_up) == len(others):
            break
        print(f"[{i}/{len(SEARCH_TERMS)}] {term}")
        for site in others:
            if site in given_up:
                continue
            df, blocked = search_with_retry(site, term, args)
            if blocked:
                given_up.add(site)
            if not df.empty:
                frames.append(df)
        if i < len(SEARCH_TERMS):
            time.sleep(random.uniform(*pause_between_terms()))
    return frames


def fetch_linkedin_details(df: pd.DataFrame, limit: int) -> pd.DataFrame:
    """Fill in description and seniority for LinkedIn rows that lack them, slowly."""
    import requests
    from bs4 import BeautifulSoup
    from markdownify import markdownify

    todo = df.index[
        (df["site"] == "linkedin") & (df["description"].map(text) == "")
    ][:limit]
    if len(todo) == 0:
        return df
    print(f"\nFetching {len(todo)} LinkedIn descriptions (about "
          + ("" if PROXIES else "1 min to cool down, then ")
          + f"{len(todo) * sum(PAUSE_LINKEDIN_DETAIL) // 2 // 60 + 1} min)")
    # Give LinkedIn a minute to cool down after the searches (not needed with proxies).
    if not PROXIES:
        time.sleep(60)
    session = requests.Session()
    session.headers.update({
        "accept": "text/html,application/xhtml+xml",
        "accept-language": "en-US,en;q=0.9",
        "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    })
    df = df.copy()
    done = 0
    for n, idx in enumerate(todo):
        if n:
            time.sleep(random.uniform(*PAUSE_LINKEDIN_DETAIL))
        job_id = re.search(r"(\d{6,})", text(df.at[idx, "job_url"]))
        if not job_id:
            continue
        url = f"https://www.linkedin.com/jobs/view/{job_id.group(1)}"
        try:
            resp = session.get(url, timeout=20, proxies=proxy_dict())
            for _ in range(PROXY_RETRIES - 1 if PROXIES else 0):
                if resp.status_code not in (403, 429):
                    break
                time.sleep(random.uniform(1, 3))  # next request gets a new address
                resp = session.get(url, timeout=20, proxies=proxy_dict())
            if resp.status_code in (403, 429):
                print(f"    blocked after {done} descriptions, waiting "
                      f"{BACKOFF_WHEN_BLOCKED}s and retrying once")
                time.sleep(BACKOFF_WHEN_BLOCKED)
                resp = session.get(url, timeout=20, proxies=proxy_dict())
        except requests.RequestException as exc:
            print(f"    ! {exc}", file=sys.stderr)
            continue
        if resp.status_code in (403, 429):
            print(f"    ! LinkedIn blocked us after {done} descriptions. "
                  "The rest will be fetched on the next run.", file=sys.stderr)
            break
        if resp.status_code != 200:
            continue
        soup = BeautifulSoup(resp.text, "html.parser")
        body = soup.find("div", class_="show-more-less-html__markup")
        if body:
            df.at[idx, "description"] = markdownify(str(body)).strip()
            done += 1
        for h3 in soup.find_all("h3", class_="description__job-criteria-subheader"):
            if "Seniority level" in h3.get_text():
                value = h3.find_next_sibling("span", class_="description__job-criteria-text")
                if value:
                    df.at[idx, "job_level"] = value.get_text(strip=True).lower()
    print(f"    got {done} descriptions")
    return df


# Titles that match the search words but are a different career. Edit freely.
EXCLUDE_TITLES = re.compile(
    r"\bsap\b|dynamics 365|salesforce|\bsoc\b|tester|clinical|hris|cyber|firmware",
    re.IGNORECASE,
)
# Positions reserved by law for people in protected categories (Legge 68/99),
# unless the posting says it's open to everyone.
RESERVED = re.compile(r"categorie protette|68/99|68/1999", re.IGNORECASE)
OPEN_TO_ALL = re.compile(r"open to all|aperta a tutti|aperto a tutti", re.IGNORECASE)


def is_reserved(title: str, description: str) -> bool:
    return bool(RESERVED.search(title)) and not OPEN_TO_ALL.search(f"{title} {description}")


def clean(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    df = df.copy()
    df["location"] = df["location"].map(flatten_location)
    df["job_type"] = df["job_type"].map(flatten_list)
    df["interval"] = df["interval"].map(flatten_list)
    return df[df["title"].fillna("").str.contains(RELEVANT_WORDS)]


COMPANY_NOISE = re.compile(
    r"\b(?:the|s\.?p\.?a\.?|s\.?r\.?l\.?|italia|italy|group|corporate|europe|latam|"
    r"inc\.?|ltd\.?|gmbh)(?!\w)",
    re.IGNORECASE,
)


def posting_key(df: pd.DataFrame) -> pd.Series:
    """Same title + first word of the company = same posting on another board."""
    title = df["title"].map(text).str.lower().str.replace(r"\W+", " ", regex=True).str.strip()
    company = (
        df["company"].map(text).str.replace(COMPANY_NOISE, "", regex=True)
        .str.lower().str.replace(r"\W+", " ", regex=True).str.strip()
        .str.split().str[0].fillna("")
    )
    return title + "|" + company


def merge(new: pd.DataFrame, old: pd.DataFrame) -> pd.DataFrame:
    """New rows win (fresher data, descriptions), but each posting keeps its first first_seen."""
    both = pd.concat([new, old], ignore_index=True)
    both = both[both["job_url"].map(text) != ""].reset_index(drop=True)
    key = posting_key(both)
    both["first_seen"] = both["first_seen"].map(text).replace("", None)
    both["first_seen"] = both.groupby(key)["first_seen"].transform("min")
    # Among copies of the same posting, prefer one that has a description.
    has_desc = both["description"].map(text).str.len() > 0
    both = both.assign(_key=key, _desc=has_desc, _order=range(len(both)))
    both = both.sort_values(["_desc", "_order"], ascending=[False, True])
    both = both.drop_duplicates("job_url").drop_duplicates("_key")
    return both.sort_values("_order").drop(columns=["_key", "_desc", "_order"])


def save(df: pd.DataFrame, out: Path, entry_only: bool, keep_senior: bool) -> pd.DataFrame:
    df = label(df)
    df = df[~df["title"].map(text).str.contains(EXCLUDE_TITLES)]
    df = df[[not is_reserved(t, d) for t, d in zip(df["title"].map(text), df["description"].map(text))]]
    if not keep_senior:
        df = df[df["level"] != "senior"]
    if entry_only:
        df = df[df["level"].isin(["internship", "entry"])]
    df = df.reindex(columns=COLUMNS).sort_values(
        ["first_seen", "date_posted"], ascending=False, na_position="last"
    )
    df.to_csv(out, index=False)
    return df


def notify(new_rows: pd.DataFrame) -> None:
    """macOS notification listing new internship and entry-level postings."""
    if new_rows.empty or sys.platform != "darwin":
        return
    top = new_rows[new_rows["level"].isin(["internship", "entry"])]
    lines = [f"{t} – {c}" for t, c in zip(top["title"], top["company"])][:3]
    title = f"{len(new_rows)} new jobs ({len(top)} internship/entry)"
    body = "; ".join(lines) or "Open jobs.csv to see them"
    script = f"display notification {json_str(body)} with title {json_str(title)} sound name \"Glass\""
    subprocess.run(["osascript", "-e", script], check=False)


def push_ntfy(new_rows: pd.DataFrame, topic: str, max_each: int = 10) -> None:
    """Phone notification for each new posting through ntfy.sh (free, no account)."""
    import requests

    if new_rows.empty or not topic:
        return
    rank = {"internship": 0, "entry": 1, "unspecified": 2, "mid-senior": 3}
    rows = new_rows.assign(_r=new_rows["level"].map(rank).fillna(9)).sort_values("_r")
    for _, row in rows.head(max_each).iterrows():
        extra = ", ".join(x for x in (row["level"], row["language"],
                                       f"{row['years_required']}y exp" if text(row["years_required"]) else "")
                          if text(x))
        msg = {
            "topic": topic,
            "title": f"{text(row['title'])[:80]} – {text(row['company'])[:40]}",
            "message": f"{extra} · {text(row['site'])} · {text(row['location'])}",
            "click": text(row["job_url"]),
            "tags": ["briefcase"],
            "priority": 4 if row["level"] in ("internship", "entry") else 3,
        }
        try:
            requests.post("https://ntfy.sh/", json=msg, timeout=10)
        except requests.RequestException as exc:
            print(f"    ! ntfy: {exc}", file=sys.stderr)
    if len(rows) > max_each:
        requests.post("https://ntfy.sh/", timeout=10, json={
            "topic": topic, "title": f"+{len(rows) - max_each} more new jobs",
            "message": "Open jobs.csv to see them all."})


def json_str(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape Milan data jobs into a CSV.")
    parser.add_argument("--sites", nargs="+", choices=ALL_SITES, default=DEFAULT_SITES,
                        help="default: linkedin indeed glassdoor (google rarely works)")
    parser.add_argument("--hours-old", type=int, default=72,
                        help="only postings from the last N hours (default 72)")
    parser.add_argument("--results", type=int, default=30,
                        help="results per site per search term (default 30)")
    parser.add_argument("--distance", type=int, default=30,
                        help="search radius around Milan, in km/miles (default 30)")
    parser.add_argument("--linkedin-results", type=int, default=60,
                        help="LinkedIn results per combined search (default 60 = 6 requests)")
    parser.add_argument("--linkedin-details", type=int, default=40,
                        help="LinkedIn descriptions to fetch per run, 0 to skip (default 40)")
    parser.add_argument("--entry-only", action="store_true",
                        help="keep only internships and entry-level roles")
    parser.add_argument("--keep-senior", action="store_true",
                        help="keep senior/lead/manager roles")
    parser.add_argument("--relabel", action="store_true",
                        help="don't search, just fetch missing LinkedIn descriptions and re-label")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT,
                        help=f"output CSV (default {DEFAULT_OUT.name} next to this script)")
    parser.add_argument("--proxies", type=Path, default=PROXY_FILE,
                        help=f"file with one proxy per line (default {PROXY_FILE.name}, used if it exists)")
    parser.add_argument("--proxy-sites", nargs="+", choices=ALL_SITES, default=["linkedin"],
                        help="sites that go through the proxies (default: linkedin only)")
    parser.add_argument("--ntfy-topic", default=os.environ.get("NTFY_TOPIC", ""),
                        help="ntfy.sh topic for phone notifications (or set NTFY_TOPIC)")
    parser.add_argument("--new-out", type=Path,
                        help="folder where each run's new postings are saved as a CSV")
    parser.add_argument("--notify", action="store_true",
                        help="show a Mac notification when new postings are found")
    args = parser.parse_args()

    # Don't let a scheduled run start while the previous one is still going.
    lock = open(HERE / ".scrape.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Another run is still going, skipping this one.")
        return

    PROXIES[:] = load_proxies(args.proxies)
    PROXY_SITES[:] = args.proxy_sites
    print(f"[{time.strftime('%Y-%m-%d %H:%M')}] "
          + (f"using {len(PROXIES)} proxies" if PROXIES else "no proxies"))

    out: Path = args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    old = pd.read_csv(out, dtype=str) if out.exists() else pd.DataFrame(columns=COLUMNS)
    old = old.reindex(columns=COLUMNS)
    old_urls = set(old["job_url"].dropna())

    frames = [] if args.relabel else scrape_all(args.sites, args)
    found = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=COLUMNS)
    new = clean(found)
    if frames:
        print(f"\nFound {found['job_url'].nunique()} different postings, "
              f"{new['job_url'].nunique()} with a relevant title.")
    new = new.reindex(columns=COLUMNS).astype(object).fillna("").astype(str)
    new["first_seen"] = date.today().isoformat()

    merged = merge(new, old).reset_index(drop=True)
    if args.linkedin_details > 0:
        merged = fetch_linkedin_details(merged, args.linkedin_details)
    result = save(merged, out, args.entry_only, args.keep_senior)
    added = len(set(result["job_url"]) - old_urls)
    print(f"\n{added} new postings added. {len(result)} in total in {out}")
    print("By level:   ", result["level"].value_counts().to_dict())
    print("By language:", result["language"].value_counts().to_dict())
    fresh = result[~result["job_url"].isin(old_urls)]
    if args.notify:
        notify(fresh)
    push_ntfy(fresh, args.ntfy_topic)
    if args.new_out and not fresh.empty:
        args.new_out.mkdir(parents=True, exist_ok=True)
        path = args.new_out / f"{time.strftime('%Y-%m-%d_%H%M', time.gmtime())}.csv"
        fresh.to_csv(path, index=False)
        print(f"New postings saved to {path}")


if __name__ == "__main__":
    main()
