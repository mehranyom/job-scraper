"""
Read each job description with a free LLM and save the useful parts in columns.

For every posting in jobs.csv that has a description and is not yet in
jobs_ai.csv, the model extracts requirements (with the tools behind each
skill), tasks, benefits, salary, contract, work mode, languages and more.
Results go to jobs_ai.csv (one row per job_url), plus jobs_enriched.csv,
which is jobs.csv with the AI columns joined on.

The LLM is any OpenAI-compatible free API, chosen with LLM_PROVIDER:
  gemini      Google AI Studio (default): free key at aistudio.google.com/apikey
  groq        Groq: free key at console.groq.com/keys (about 100 calls a day)
  openrouter  OpenRouter ":free" models (about 50 calls a day)
The key goes in the LLM_API_KEY secret. LLM_MODEL picks a model; if it is not
set, the script asks the provider for its model list and takes a small, fast one.
(GitHub Models, the first choice, was retired by GitHub in July 2026.)
Each run handles only a few postings, newest first, to stay inside free limits.

Usage:
    LLM_API_KEY=... python enrich_jobs.py --jobs data/jobs.csv --out data/jobs_ai.csv --max 6
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests

PROVIDERS = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "groq": "https://api.groq.com/openai/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}
# When LLM_MODEL is not set: the first available model whose id contains one of
# these (checked in order), so the script keeps working when providers rename models.
PREFERRED = {
    "gemini": ["flash-lite", "flash"],
    "groq": ["gpt-oss-120b", "gpt-oss-20b", "llama"],
    "openrouter": [":free"],
}
MAX_DESC_CHARS = 9000  # long descriptions are cut, the important parts come first

# Columns written to jobs_ai.csv, in this order. List fields are joined with " | ".
AI_COLUMNS = [
    "job_url",
    "ai_summary",
    "ai_role_type",
    "ai_seniority",
    "ai_years_experience",
    "ai_education",
    "ai_languages",
    "ai_must_have",
    "ai_nice_to_have",
    "ai_skills_tools",
    "ai_tasks",
    "ai_benefits",
    "ai_salary",
    "ai_contract",
    "ai_work_mode",
    "ai_work_location",
    "ai_start_or_duration",
    "ai_how_to_apply",
    "ai_red_flags",
    "ai_model",
    "ai_extracted_at",
]

SYSTEM_PROMPT = """You read job postings (Italian or English) and extract facts into JSON.
Rules:
- Use only what the posting says. If something is not stated, use "" or [].
  Never guess a salary, a number of years or a benefit.
- Write every value in English, short and plain (translate Italian).
- One idea per list item, at most about 15 words each.
- "skills_tools": for each skill or requirement area in the posting, list the
  concrete tools/technologies the posting names for it. If the posting names a
  skill but no tool, add the 1-3 tools most commonly used for that skill and mark
  them with "(typical)". Example:
  {"skill": "Data visualisation", "tools": ["Power BI", "Tableau (typical)"]}
Return exactly this JSON object:
{
 "summary": "one sentence: what the job is",
 "role_type": "e.g. Data analyst, BI analyst, Data engineer, Risk consultant, Business analyst",
 "seniority": "internship | graduate/entry | junior | mid | senior | not stated",
 "years_experience": "e.g. 0, 1-3, 3+ or not stated",
 "education": "degree level and fields asked for",
 "languages": ["e.g. Italian (fluent)", "English (professional)"],
 "must_have": ["required skills or qualifications"],
 "nice_to_have": ["preferred / a plus"],
 "skills_tools": [{"skill": "...", "tools": ["..."]}],
 "tasks": ["main responsibilities"],
 "benefits": ["what they offer: pay, training, meal vouchers, remote days, ..."],
 "salary": "as stated, e.g. EUR 30,000/year or EUR 800/month stipend, else ''",
 "contract": "e.g. internship (curricular/extra-curricular), fixed-term, permanent",
 "work_mode": "on-site | hybrid | remote | not stated",
 "work_location": "city / office",
 "start_or_duration": "start date or internship length if stated",
 "how_to_apply": "special instructions (e.g. send a 10-line note), else ''",
 "red_flags": ["things that may block a fresh MSc student, e.g. 3+ years required, native Italian, protected category only"]
}"""


def pick_model(base: str, provider: str, key: str) -> str:
    """Ask the provider which models exist and take the preferred kind."""
    r = requests.get(f"{base}/models", headers={"Authorization": f"Bearer {key}"}, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"could not list models: HTTP {r.status_code}: {r.text[:300]!r}")
    ids = [m.get("id", "") for m in r.json().get("data", [])]
    ids = [i.split("/", 1)[1] if provider == "gemini" and i.startswith("models/") else i for i in ids]
    usable = [i for i in ids if not any(w in i for w in ("embedding", "tts", "image", "audio", "live", "whisper", "guard"))]
    for want in PREFERRED.get(provider, []):
        hits = sorted((i for i in usable if want in i and "preview" not in i and "exp" not in i), reverse=True)
        if hits:
            return hits[0]
    if usable:
        return usable[0]
    raise RuntimeError("the provider returned no usable models")


def call_model(description: str, title: str, company: str, key: str, model: str, base: str) -> dict:
    """Send one posting to the LLM and return the parsed JSON answer."""
    user = f"Job title: {title}\nCompany: {company}\n\nPosting:\n{description[:MAX_DESC_CHARS]}"
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user},
        ],
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    r = requests.post(f"{base}/chat/completions", headers=headers, json=body, timeout=120)
    if r.status_code == 400 and "response_format" in r.text:
        body.pop("response_format")  # some models don't support JSON mode; the prompt still asks for JSON
        r = requests.post(f"{base}/chat/completions", headers=headers, json=body, timeout=120)
    if r.status_code == 429:
        raise RateLimited(r.headers.get("retry-after", "?"))
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]!r}")
    try:
        text = r.json()["choices"][0]["message"]["content"]
    except Exception:
        raise RuntimeError(f"unexpected answer (HTTP {r.status_code}, "
                           f"{r.headers.get('content-type')}): {r.text[:300]!r}")
    return parse_json(text)


def parse_json(text: str) -> dict:
    """Read the model's JSON, also when it is wrapped in ```json fences or extra text."""
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.strip("`")
        t = t[4:] if t.lower().startswith("json") else t
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        start, end = t.find("{"), t.rfind("}")
        if start != -1 and end > start:
            return json.loads(t[start:end + 1])
        raise RuntimeError(f"model did not return JSON: {text[:300]!r}")


class RateLimited(Exception):
    pass


def _list(x) -> str:
    if isinstance(x, list):
        return " | ".join(str(i).strip() for i in x if str(i).strip())
    return str(x or "").strip()


def to_row(url: str, data: dict, model: str) -> dict:
    """Flatten the model's JSON into one CSV row."""
    skills = []
    for item in data.get("skills_tools") or []:
        if isinstance(item, dict):
            tools = ", ".join(item.get("tools") or [])
            skills.append(f"{item.get('skill', '').strip()}: {tools}" if tools else item.get("skill", ""))
        else:
            skills.append(str(item))
    return {
        "job_url": url,
        "ai_summary": _list(data.get("summary")),
        "ai_role_type": _list(data.get("role_type")),
        "ai_seniority": _list(data.get("seniority")),
        "ai_years_experience": _list(data.get("years_experience")),
        "ai_education": _list(data.get("education")),
        "ai_languages": _list(data.get("languages")),
        "ai_must_have": _list(data.get("must_have")),
        "ai_nice_to_have": _list(data.get("nice_to_have")),
        "ai_skills_tools": " | ".join(s for s in skills if s),
        "ai_tasks": _list(data.get("tasks")),
        "ai_benefits": _list(data.get("benefits")),
        "ai_salary": _list(data.get("salary")),
        "ai_contract": _list(data.get("contract")),
        "ai_work_mode": _list(data.get("work_mode")),
        "ai_work_location": _list(data.get("work_location")),
        "ai_start_or_duration": _list(data.get("start_or_duration")),
        "ai_how_to_apply": _list(data.get("how_to_apply")),
        "ai_red_flags": _list(data.get("red_flags")),
        "ai_model": model,
        "ai_extracted_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
    }


def pick_todo(jobs: pd.DataFrame, done: set[str]) -> pd.DataFrame:
    """Postings with a real description and no AI row yet; best candidates first."""
    has_desc = jobs["description"].fillna("").str.len() > 200
    todo = jobs[has_desc & ~jobs["job_url"].isin(done)].copy()
    # Internships and entry-level first, then newest first.
    order = {"internship": 0, "entry": 1, "unspecified": 2, "mid-senior": 3}
    todo["_lvl"] = todo.get("level", pd.Series(index=todo.index, dtype=str)).map(order).fillna(2)
    todo["_seen"] = pd.to_datetime(todo.get("first_seen"), errors="coerce")
    return todo.sort_values(["_seen", "_lvl"], ascending=[False, True])


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--jobs", default="jobs.csv")
    p.add_argument("--out", default="jobs_ai.csv")
    p.add_argument("--enriched", default=None, help="also write jobs.csv + AI columns here (default: next to --out)")
    p.add_argument("--max", type=int, default=6, help="postings to process this run (free limit ~150/day)")
    p.add_argument("--provider", default=os.environ.get("LLM_PROVIDER") or "gemini", choices=sorted(PROVIDERS))
    p.add_argument("--model", default=os.environ.get("LLM_MODEL") or "", help="default: picked from the provider's list")
    p.add_argument("--pause", type=float, default=7, help="seconds between calls (free limits are ~10-15/min)")
    args = p.parse_args()

    key = os.environ.get("LLM_API_KEY", "").strip()
    if not key:
        print("No LLM_API_KEY secret: skipping AI extraction.")
        return 0
    base = PROVIDERS[args.provider]
    model = args.model or pick_model(base, args.provider, key)
    print(f"Provider: {args.provider}, model: {model}")

    jobs = pd.read_csv(args.jobs, dtype=str)
    out = Path(args.out)
    ai = pd.read_csv(out, dtype=str) if out.exists() else pd.DataFrame(columns=AI_COLUMNS)
    todo = pick_todo(jobs, set(ai["job_url"].dropna()))
    print(f"{len(todo)} postings waiting for AI extraction; doing up to {args.max} now.")

    rows, failed = [], 0
    for _, job in todo.head(args.max).iterrows():
        try:
            data = call_model(job["description"], job.get("title", ""), job.get("company", ""), key, model, base)
            rows.append(to_row(job["job_url"], data, f"{args.provider}/{model}"))
            print(f"  ok   {job.get('company', '')} | {job.get('title', '')}")
        except RateLimited as e:
            print(f"  free limit reached (retry after {e}s): stopping, the rest waits for the next run.")
            break
        except Exception as e:  # one bad posting must not stop the others
            failed += 1
            print(f"  fail {job.get('company', '')} | {job.get('title', '')}: {e}")
            if failed >= 3:
                print("  3 failures in a row: stopping this run.")
                break
        time.sleep(args.pause)

    if rows:
        ai = pd.concat([ai, pd.DataFrame(rows)], ignore_index=True)
        ai = ai.drop_duplicates("job_url", keep="last")[AI_COLUMNS]
        ai.to_csv(out, index=False)

    enriched = Path(args.enriched) if args.enriched else out.with_name("jobs_enriched.csv")
    jobs.merge(ai, on="job_url", how="left").to_csv(enriched, index=False)
    print(f"Saved {len(rows)} new AI rows ({len(ai)} total) to {out}, and {enriched}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
