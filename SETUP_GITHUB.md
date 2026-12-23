# Run the scraper every 30 minutes on GitHub (free)

How it works:

- **Public repo `job-scraper`**: the code and the workflow. GitHub Actions is free with no minute limit for public repos. Nothing private goes here: the proxy password and your ntfy topic are stored as encrypted GitHub Secrets.
- **Private repo `job-hunt-data`**: `jobs.csv`, plus a `new/` folder with one CSV per run that found something new. Claude reads this repo to prepare your applications.
- **cron-job.org** starts the workflow every 30 minutes, on time.
- **ntfy** sends a notification to your phone for every new posting. Tap it to open the posting.

Total setup time is about 30 minutes. Replace `YOUR-USERNAME` with your GitHub username everywhere below.

---

## 1. Phone notifications (ntfy)

1. Install the **ntfy** app on your phone (App Store / Google Play).
2. Make up a long random topic name. Anyone who knows it can read your notifications, so don't use something guessable. In Terminal:
   ```bash
   python3 -c "import secrets; print('jobs-' + secrets.token_hex(8))"
   ```
3. In the app, tap **+**, paste that name, and subscribe. Keep the name for step 4.

## 2. Proxies

Buy rotating residential proxies (Italy, new IP per request) and copy the line `username:password@host:port`, as described in the chat.

## 3. The two GitHub repos

**Private data repo**

1. Go to <https://github.com/new>. Name: `job-hunt-data`. Choose **Private**. Tick **Add a README file**. Create.
2. Click **Add file > Upload files** and upload your current `jobs.csv` from the `job-scraper` folder. Commit.

**Public code repo**

1. Go to <https://github.com/new>. Name: `job-scraper`. Choose **Public**. Don't add a README. Create.
2. In Terminal:
   ```bash
   cd ~/Desktop/job-hunt/job-scraper
   mkdir -p .github/workflows && mv workflow/scrape.yml .github/workflows/ && rmdir workflow
   git init -b main
   git add .
   git status
   ```
   Check the list: `.github/workflows/scrape.yml` must be in it, and `jobs.csv`, `proxies.txt` and `.venv` must **not** be in it (the `.gitignore` file keeps them out). Then:
   ```bash
   git commit -m "Job scraper"
   git remote add origin https://github.com/YOUR-USERNAME/job-scraper.git
   git push -u origin main
   ```

## 4. Secrets and settings

**Token so the workflow can save jobs.csv**

1. GitHub > your picture > **Settings > Developer settings > Personal access tokens > Fine-grained tokens > Generate new token**.
2. Name: `job-scraper data`. Expiration: 1 year. Repository access: **Only select repositories > job-hunt-data**.
3. Permissions > Repository permissions > **Contents: Read and write**. Generate, and copy the token.

**Add the secrets to the code repo**

Open `job-scraper` on GitHub > **Settings > Secrets and variables > Actions**.

On the **Secrets** tab, click **New repository secret** three times:

| Name | Value |
| --- | --- |
| `DATA_REPO_TOKEN` | the token you just made |
| `PROXIES` | your proxy line, `username:password@host:port` |
| `NTFY_TOPIC` | your ntfy topic name |

On the **Variables** tab, click **New repository variable**:

| Name | Value |
| --- | --- |
| `DATA_REPO` | `YOUR-USERNAME/job-hunt-data` |

## 5. First test run (also pulls the last month)

1. In `job-scraper` on GitHub, open the **Actions** tab. If asked, enable workflows.
2. Click **scrape** > **Run workflow**, set "Only postings from the last N hours" to `720`, and run it.
3. Click the run to watch the log. It should say `using 1 proxies` and show LinkedIn results without 429 errors. Your phone gets the first notifications, and `jobs.csv` in `job-hunt-data` updates.

## 6. Every 30 minutes with cron-job.org

**Token so cron-job.org can start the workflow**

1. Make another fine-grained token like in step 4. Name: `cron-job`. Repository access: **only `job-scraper`**. Permissions: **Actions: Read and write**. Copy it.

**The cron job**

1. Sign up for free at <https://cron-job.org> and click **Create cronjob**.
2. Title: `job scraper`. URL:
   ```
   https://api.github.com/repos/YOUR-USERNAME/job-scraper/actions/workflows/scrape.yml/dispatches
   ```
3. Schedule: **Every 30 minutes**.
4. Open the **Advanced** tab:
   - Request method: **POST**
   - Headers (add three):
     - `Authorization` = `Bearer THE-CRON-JOB-TOKEN`
     - `Accept` = `application/vnd.github+json`
     - `X-GitHub-Api-Version` = `2022-11-28`
   - Request body: `{"ref":"main"}`
5. Save, then click **Test run**. A response of **204** means it worked, and a new run appears in the Actions tab.

## 7. Let Claude act on new postings

Connect GitHub to Claude and tell Claude in the project. Claude then checks `job-hunt-data/new/` on a schedule, scores each new posting against your CV, and prepares a tailored CV and cover note for the good matches.

---

## Good to know

- If you installed the Mac schedule earlier, turn it off so both don't run: `bash schedule/uninstall.sh`.
- Run logs are public in a public repo, but they only show counts, never titles or secrets.
- Tokens expire after a year. When notifications stop, check the Actions tab first.
- To pause everything, disable the job on cron-job.org.
