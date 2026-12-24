# Milan job scraper

`scrape_jobs.py` searches job boards for data science, data analyst, ML and economics analyst roles in and around Milan, and saves them in `jobs.csv` in this folder.

## Setup (once)

Open Terminal in this folder and run:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

You need Python 3.10 or newer (`python3 --version`).

## Run it

```bash
source .venv/bin/activate
python scrape_jobs.py
```

It takes a few minutes, because it waits a few seconds between searches so the sites don't block it. Each run adds only new postings to `jobs.csv`, and the `first_seen` column shows the day each one was found. Sort by it to see what's new.

Useful options:

| Option | What it does |
| --- | --- |
| `--hours-old 24` | only postings from the last 24 hours (default 72) |
| `--sites indeed glassdoor` | only some sites (choices: linkedin, indeed, glassdoor, google; default: the first three) |
| `--results 50` | results per site for each search term (default 30) |
| `--entry-only` | keep only internships and entry-level roles |
| `--linkedin-details 0` | skip fetching LinkedIn descriptions (default: 40 per run) |
| `--keep-senior` | keep senior, lead and manager roles (dropped by default) |
| `--relabel` | don't search: just fetch missing LinkedIn descriptions and re-label `jobs.csv` |

## The labels in jobs.csv

| Column | Values |
| --- | --- |
| `level` | `internship` (intern, stage, tirocinio…), `entry` (junior, graduate, neolaureato…, LinkedIn's "Entry level", or the description says new graduates are welcome), `mid-senior` (LinkedIn's "Mid-Senior level", often still fine for juniors), `unspecified` (no level stated, so read it) |
| `language` | `english`, `italian`, `mixed`, or `unknown` when there's no description to check |
| `years_required` | the smallest "N years of experience" the description asks for, if any |

To change what it searches for, edit `SEARCH_TERMS` at the top of the script.

## Which sites it covers

| Site from our plan | Covered? |
| --- | --- |
| LinkedIn | Yes |
| Indeed (it.indeed.com) | Yes |
| Glassdoor (glassdoor.it) | Yes, though it has few Italian postings |
| InfoJobs.it | No. Google Jobs would cover it, but Google blocks scripts, so it's off by default |
| Company careers pages | No, same reason |
| AlmaLaurea | No, check it by hand |
| University job portal | No, it needs your login, so check it by hand |

## When a site blocks the script

LinkedIn (error 429) and Glassdoor (error 403) block scripts that send too many requests. The script searches one site at a time with 10–20 second pauses. When a site blocks it, it waits 90 seconds and tries once more. If it's still blocked, it skips that site for the rest of the run. LinkedIn descriptions are fetched slowly at the end, 40 per run, and any left over are fetched on the next run.

If LinkedIn keeps blocking you, run the script once a day at most, or run `--sites indeed glassdoor` and add LinkedIn back the next day. The block is on your internet connection and usually lifts within a few hours. Don't run it while you're logged in to LinkedIn in a browser on the same network if you're worried about your account.

## Proxies

LinkedIn blocks your connection after a few dozen requests. With proxies, requests come from different internet addresses, so the limit is spread out. The script never logs in to LinkedIn, so your account isn't involved either way. Note that using proxies to get around LinkedIn's limits goes against its terms of use.

1. Buy rotating **residential** proxies from a provider. Datacenter proxies are cheaper but LinkedIn blocks most of them.
2. Copy `proxies.example.txt` to `proxies.txt` and put one proxy per line, like `user:password@host:port`.
3. Run the script as usual. It prints `using N proxies` at the start. Delete or rename `proxies.txt` to stop using them.

## Run it automatically every 30 minutes

```bash
bash schedule/install.sh        # every 30 minutes; or e.g. "bash schedule/install.sh 60"
bash schedule/uninstall.sh      # to stop
```

Each scheduled run looks only at postings from the last 2 hours, so it sends few requests, and shows a Mac notification when it finds new postings. The output goes to `logs/scrape.log`. The Mac has to be awake for it to run.

If `logs/launchd.err` says "Operation not permitted", macOS is blocking background access to the Desktop. Either move the `job-hunt` folder out of Desktop (for example to your home folder) and run `install.sh` again, or give `/bin/bash` Full Disk Access in System Settings > Privacy & Security.

## AI extraction (free LLM)

After each scrape, `enrich_jobs.py` sends a few new job descriptions to a free LLM
and saves what it finds in `jobs_ai.csv` in the data repo, one row per `job_url`:

summary, role type, seniority, years of experience, education, languages,
must-have and nice-to-have requirements, **skills with the tools behind each one**
(tools the posting doesn't name are marked "(typical)"), tasks, benefits, salary,
contract, work mode, location, start/duration, how to apply, and red flags.

`jobs_enriched.csv` is `jobs.csv` with those columns joined on, ready to open in Excel.

Setup (once):
1. Get a free Gemini API key at https://aistudio.google.com/apikey (no card needed).
2. In this repo: Settings > Secrets and variables > Actions > New repository secret,
   name `LLM_API_KEY`, value = the key.
3. Optional variables (same page, Variables tab): `LLM_PROVIDER` = `gemini` (default),
   `groq` or `openrouter`; `LLM_MODEL` to force a model. Without `LLM_MODEL` the script
   picks a small, fast model from the provider's list.

Each run handles 6 postings (newest first). If the free limit is reached or the model
is down, the step stops quietly and the scrape is still saved.
GitHub Models, the first choice, was retired by GitHub in July 2026.
