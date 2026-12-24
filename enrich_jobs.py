"""
Read each job description with a free LLM and save the useful parts in columns.

For every posting in jobs.csv that has a description and is not yet in
jobs_ai.csv, the model extracts requirements (with the tools behind each
skill), tasks, benefits, salary, contract, work mode, languages and more.
Results go to jobs_ai.csv (one row per job_url), plus jobs_enriched.csv,
which is jobs.csv with the AI columns joined on.

The LLM is GitHub Models, which is free inside GitHub Actions: the workflow's
own GITHUB_TOKEN is enough (the job needs `permissions: models: read`).
Free limits are small (roughly 15 requests a minute and 150 a day for the
smaller models), so each run handles only a few postings, newest first.

Usage:
    python enrich_jobs.py --jobs data/jobs.csv --out data/jobs_ai.csv --max 6
    GITHUB_TOKEN=... python enrich_jobs.py ...       # run locally with a PAT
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

ENDPOINT = "https://models.github.ai/inference/chat/completions"
DEFAULT_MODEL = "openai/gpt-4.1-mini"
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


def call_model(description: str, title: str, company: str, token: str, model: str) -> dict:
    """Send one posting to GitHub Models and return the parsed JSON answer."""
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
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    r = requests.post(ENDPOINT, headers=headers, json=body, timeout=90)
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
    p.add_argument("--model", default=os.environ.get("LLM_MODEL", DEFAULT_MODEL))
    p.add_argument("--pause", type=float, default=4.5, help="seconds between calls (free limit ~15/min)")
    args = p.parse_args()

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_MODELS_TOKEN")
    if not token:
        print("No GITHUB_TOKEN: skipping AI extraction.")
        return 0

    jobs = pd.read_csv(args.jobs, dtype=str)
    out = Path(args.out)
    ai = pd.read_csv(out, dtype=str) if out.exists() else pd.DataFrame(columns=AI_COLUMNS)
    todo = pick_todo(jobs, set(ai["job_url"].dropna()))
    print(f"{len(todo)} postings waiting for AI extraction; doing up to {args.max} now.")

    rows, failed = [], 0
    for _, job in todo.head(args.max).iterrows():
        try:
            data = call_model(job["description"], job.get("title", ""), job.get("company", ""), token, args.model)
            rows.append(to_row(job["job_url"], data, args.model))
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
