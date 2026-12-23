# Job Radar

A personal job-alert agent for a fresh CS graduate. Every 2 hours it collects new jobs in the **UAE (first) and India**,
throws out the ones a fresher can't get, scores the rest against a resume with Gemini, and sends the good ones to
Telegram. It runs on GitHub Actions and free API tiers, so it costs nothing to run.

An alert looks like this:

```
🇦🇪 82/100 · Graduate Software Engineer
Acme · Dubai
Posted 3h ago · via Greenhouse
✅ Fresher-friendly · Experience: 0-1 years · Visa: provided
Why: Python and React match the stack; the role asks for a recent CS graduate.
Missing: Kubernetes
Apply: https://boards.greenhouse.io/acme/jobs/123
#a1b2c3
```

## How it works

```
 sources ──► dedupe ──► rule filter ──► Gemini score ──► quality gate ──► Telegram
 (APIs, alert emails)                   (0-100 vs resume)  (hard stops)   (+ cover note)
```

1. **Collect.** Company job boards (Greenhouse, Lever, Ashby, SmartRecruiters, Workable), big-company career sites
   (Amazon, Microsoft, Qualcomm, NVIDIA, JPMorgan, Oracle, Optum, Genpact, IBM, Emirates and more), Kerala's IT parks
   (Infopark, Technopark), the JSearch API, and job-alert emails from LinkedIn, Indeed, Naukri, Glassdoor, Bayt and
   NaukriGulf (read-only IMAP). Sources are fetched at the same time. Job boards aren't scraped, with two exceptions:
   LinkedIn's emails don't say how old a job is, so its public job page is read for the date (at most 40 a run), and
   Infopark's public job list has no feed, so its pages are read.
2. **Dedupe.** Exact matches by job id, plus reposts: the same company and title written differently
   ("3Wheels.Ai" / "3Wheels AI", "(Fresher)", "Remote Work").
3. **Rule filter.** Drops senior titles (unless they also say intern, junior or graduate), other countries, old
   postings (over 2 days, or 30 on boards that state a closing date), postings asking for more years than you have,
   blocked companies, and fake internships (paid courses, certificate mills, training fees).
4. **Score.** Gemini rates each remaining job 0-100 against `resume.md` and lists the posting's hard requirements.
5. **Gate.** Whatever the score, a job is dropped if the model says it isn't fresher-friendly or needs too many years.
   A requirement the resume doesn't meet drops it too, except a single one in a strong match (80+): that is sent with
   the requirement named, for you to judge. Jobs from alert emails only have a title, so their score is capped at
   70 and marked "Title only".
6. **Send.** Telegram alerts, UAE first. Strong matches (80+) also get a fact-checked cover note.

Everything is stored in SQLite, so a job is never sent or scored twice.

## Quick start (local)

```bash
pip install -r requirements.txt
cp .env.example .env              # add at least TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID (see "Keys")
python -m job_radar.main --dry-run
```

`--dry-run` prints the alerts instead of sending them and doesn't record jobs as seen. To try a single source, add
`--source lever` (or `ashby`, `email`, `ibm`, `emirates`, `amazon`, `workday`, `eightfold`, `oracle`,
`talentbrew`, `phenom`, `infopark`, `technopark`, `jsearch`). JSearch uses real quota even in a dry run.

Then:

1. Edit `config.yaml`: target roles, skills, cities and job boards.
2. Write `resume.md` (gitignored), with no name, phone, email or links, because this text is sent to Gemini.
   If you hold a UAE residence visa, say so: UAE jobs are judged against it.
3. Run the tests: `python -m pytest && python -m ruff check .`

## Keys

Only Telegram is required. Each of the others switches on one feature.

| Secret | What it enables | Where to get it |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | Alerts | Telegram → **@BotFather** → `/newbot` |
| `TELEGRAM_CHAT_ID` | Alerts | Message your bot, open `https://api.telegram.org/bot<TOKEN>/getUpdates`, copy `message.chat.id` |
| `GEMINI_API_KEY` | Scoring, cover notes, `/cv` | https://aistudio.google.com → Get API key (free). Without it, every job that passes the rule filter is sent |
| `RAPIDAPI_KEY` | JSearch source | https://rapidapi.com → subscribe to **JSearch** (free, 200 requests/month) |
| `IMAP_USER`, `IMAP_APP_PASSWORD` | Job-alert emails | A separate Gmail account → turn on 2-Step Verification → https://myaccount.google.com/apppasswords |
| `RESUME_TEXT` | Scoring on GitHub Actions | The full text of `resume.md` |
| `CV_NAME`, `CV_CONTACT` | The `/cv` PDF header | Your name, and one line like `+91 ... \| you@mail.com \| linkedin.com/in/you` |
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | Adzuna source (India) | https://developer.adzuna.com. Optional, off by default |

Company job boards need no key.

## Deploy on GitHub Actions

1. Push this folder to a **private** GitHub repo. `.env`, `resume.md` and `data/` are gitignored.
2. Go to Settings → Secrets and variables → Actions and add the secrets from "Keys".
3. Open the Actions tab → **job-radar** → *Run workflow* to test it.

GitHub's own schedule (`.github/workflows/run.yml`, every 6 hours) is only a fallback, because GitHub delays and
skips scheduled runs and in practice fires them 2-4 times a day. For a reliable run every 2 hours, set up the
Cloudflare Worker below.

**State between runs:** after each run `data/state.db` is force-pushed as a single commit to a `state` branch, and
restored at the start of the next run. Overlapping runs queue instead of running at the same time.

**Cost:** each run takes about 2-3 minutes. Every 2 hours that's about 720 minutes a month, inside the 2,000 free
minutes a private repo gets.

## Telegram commands and the Cloudflare Worker

Send commands to the bot:

| Command | What it does |
|---|---|
| `/cover #ref` | A cover note for that job (`#ref` is the last line of each alert) |
| `/cv #ref` | A one-page PDF CV tailored to that job |
| `/why #ref` | The full score breakdown |
| `/pause`, `/resume` | Hold alerts, then send what was held |
| `/status` | Last run, Gemini and JSearch use, failing sources |

Without the Worker, commands are answered at the next run. `worker/worker.js` is a free Cloudflare Worker that
answers them in about a minute, and also starts the job run every 2 hours:

1. **GitHub token:** create a fine-grained token for this repo only, with **Actions: Read and write**, valid for about
   a year.
2. **Worker:** in Cloudflare, go to Workers & Pages → Create → Worker, paste `worker/worker.js` and Deploy. Under
   Settings → Variables and Secrets add `TELEGRAM_SECRET` (any random string), `TELEGRAM_BOT_TOKEN`,
   `TELEGRAM_CHAT_ID`, `GITHUB_TOKEN` and `GITHUB_REPO` (`owner/repo`).
3. **Webhook:** point Telegram at the Worker:
   `https://api.telegram.org/bot<TOKEN>/setWebhook?url=<WORKER_URL>&secret_token=<TELEGRAM_SECRET>`.
   Then set `telegram.webhook: true` in `config.yaml`.
4. **Schedule:** go to Worker → Settings → Triggers → Cron Triggers and add `0 */2 * * *` (every 2 hours, UTC).

The Worker answers only your chat id and checks Telegram's secret header. If GitHub refuses a run, for example
because the token expired, it tells you on Telegram. To undo, call `deleteWebhook` and set `telegram.webhook: false`.

## Configuration (`config.yaml`)

| Section | What to set |
|---|---|
| `profile` | Target roles, skills, `experience_max_years` (default 1) |
| `locations` | UAE and India cities; UAE has priority 1 |
| `filters` | Title keywords to include and exclude, `exclude_companies`, `max_job_age_days` |
| `scoring` | Gemini model, `notify_threshold` (65), `title_only_max_score` (70), daily request budget |
| `cover` | When cover notes are written (`min_score` 80, `max_per_run` 3) |
| `companies` | Job board names per platform, e.g. `greenhouse: [celonis, agoda]` |
| `portals` | Emirates, IBM and Amazon career sites, and the Infopark and Technopark job boards, on or off |
| `workday` | Workday career sites known to answer, with an optional country, e.g. Genpact in India, DXC in the UAE |
| `eightfold`, `oracle`, `talentbrew`, `phenom` | Big-company career sites by platform (company, site URL, plus `domain` or `site`) |
| `jsearch` | Up to 3 queries, blocked publishers, monthly budget |
| `page_watch` | Career pages to watch for any change |
| `jobspy` | Optional scraper, off (see "Deliberately left out") |

To find a company's board name, open its careers page: `boards.greenhouse.io/<name>`, `jobs.lever.co/<name>`,
`jobs.ashbyhq.com/<name>`, `apply.workable.com/<name>`. The boards in `config.yaml` were picked from
[job-board-aggregator](https://github.com/Riley-Dorrington/job-board-aggregator)'s public data because they post
UAE/India tech or entry-level jobs. Each board is one request per run.

## Sources

| Source | Gives | Notes |
|---|---|---|
| Greenhouse, Lever, Ashby, Workable | Full description, direct link | Best quality: the posting comes straight from the company |
| SmartRecruiters (Etihad, talabat, Masdar, Bosch and more) | Direct link, full description | Public Posting API, UAE and India. Descriptions for up to 8 new postings per company per run |
| Emirates Group | Title and location | The site's own search feed. It has no per-job links, so alerts link to the search page |
| IBM | Entry-level and internship roles in UAE and India | An undocumented API: it may break |
| Amazon | Tech roles in UAE and India, full description | An undocumented feed: it may break |
| Eightfold (Microsoft, Qualcomm, NVIDIA, Micron, Vodafone, PayPal) | Direct link, full description | Undocumented search API. Descriptions for up to 8 new postings per site per run; the rest wait |
| Oracle Cloud (JPMorgan Chase, Oracle) | Direct link, full description | Public careers REST API. Same description cap |
| TalentBrew (Optum / UnitedHealth Group) | Direct link, full description and date from the job page | Undocumented. The list has no dates, so each new posting's page is fetched (8 per run) |
| Workday (Genpact, DXC) | Direct link, offices in the configured country, full description when the site allows | Postings from the last 3 days. The site rate-limits description requests; refused ones go out title-only |
| Phenom (ADNOC) | Direct link, full description | Undocumented widget API. UAE and India, last 3 days, 8 descriptions per run. Titles marked for UAE Nationals are filtered out |
| Infopark, Technopark (IT parks in Kochi and Trivandrum) | Full description, application email, closing date | Mostly small companies that rarely post elsewhere. Open jobs up to 30 days old count as new, and each is alerted at most once. The boards cover every trade, so the title must contain an `include_keywords` or `target_roles` word. 20 descriptions per park per run |
| JSearch | Jobs from Google Jobs | Runs about twice a day to fit 200 requests/month. Paywalled publishers are skipped |
| Alert emails | Title, company, link | Read-only: nothing is deleted or marked as read. Scored on the title only |
| Page watcher | "Page changed" alerts | For career pages with no API |

The email parsers for LinkedIn, Indeed, Naukri and Glassdoor are tested against real, anonymised emails in
`tests/fixtures/`, and those for Bayt and NaukriGulf against copies of their real layouts. GulfTalent's is a guess, so
you get one alert per email (subject and first link) until a sample is added. Links are cut down to the public job
page, because these emails' links can log the reader in.

## Quality checks

These come from problems found in real alerts:

- **Experience:** "3+ years", "4-6 years" and similar wording is caught before scoring, while "up to 2 years" and
  "0-3+ years" stay in. The model then checks again, with the full posting.
- **Must-haves:** the model lists hard requirements (years, degree, certification, language, residency). An unmet one
  drops the job, or is named in the alert when it is the only one and the job scores 80 or more.
- **Fake internships:** a posting is dropped when it shows two or more of these signs: a Google Form apply link, a
  "performance-based stipend up to ...", a completion certificate plus a letter of recommendation, or "working
  professionals and career switchers can apply". Training fees and `exclude_companies` are dropped as well.
- **Unpaid internships:** these stay in, with "⚠️ Unpaid" after the title when the posting says so. No mark doesn't
  mean it is paid: many postings don't mention pay.
- **Title-only jobs:** alert-email jobs are capped at 70 and labelled, so you know to read the posting first.
- **Links:** company-board alerts link straight to the posting. Email and aggregator alerts also get "Other
  listings", a Google search for the exact company and title.
- **Prompt injection:** hidden HTML and invisible characters are removed from postings before the model sees them,
  and text aimed at an AI ("ignore previous instructions") is flagged in the alert.

## Cover notes and tailored CVs

For jobs scoring 80+, Gemini drafts a short cover note from `resume.md` and the posting. Code then checks that every
name and number in it appears in the resume or the posting, a second call reviews it as a hiring manager would, it
gets one revision, and a note that still has an unsupported claim is not sent. `/cv #ref` works the same way: it
reorders and rewords the resume for that job, and refuses to add anything the resume doesn't support.

Read every note before using it. The checks stop invented facts, not bland writing.

## Limits and free tiers

| Service | Limit | How Job Radar stays inside it |
|---|---|---|
| Gemini (free tier) | About 500 requests a day and 15 a minute per model | Counts every request, pauses 4.5 s between calls, stops at the limit and warns at 450. Scores each job once |
| JSearch (free) | 200 requests a month | Stops at 190. Twice a day, with 3 queries. Set `renews_on_day` to the day you subscribed, when the count restarts |
| GitHub Actions | 2,000 minutes a month (private repo) | About 720 minutes at one run every 2 hours |

If Gemini fails, UAE jobs are sent unscored rather than missed, and India jobs are retried next run. On the free tier
Google may use prompts to improve its products, which is why `resume.md` has no name or contact details.

## Deliberately left out

- **Most Workday sites:** most Workday career sites block non-browser clients through Cloudflare (HTTP 429). Getting
  past that would mean disguising the tool as a browser, so those companies are covered through their LinkedIn alerts
  instead. Sites that do answer, like Genpact's, go under `workday` in `config.yaml`.
- **JobSpy** (LinkedIn, Indeed, Glassdoor, Naukri, Bayt): built in but off, because it scrapes those sites against
  their terms and is often blocked from GitHub's servers. To try it locally: `pip install python-jobspy`, set
  `jobspy.enabled: true`, then run `--dry-run --source jobspy`.
- **Auto-apply** (as in AIHawk): Job Radar stops at find, score and draft. You read the job and click Submit.

## Measuring the scorer

1. `python -m job_radar.eval sample` saves about 40 live postings to `eval/labels.csv`.
2. Mark each one `apply` or `skip`.
3. `python -m job_radar.eval run` scores them and prints, for each threshold, how many of your `apply` jobs would
   alert and how many alerts you'd skip. It also prints the jobs where you and the model disagree most.

## Project layout

```
job_radar/
  main.py         the pipeline: fetch, filter, score, notify, save
  filter.py       rule filter, quality gate, repost detection
  scorer.py       Gemini scoring prompt and daily budget
  notify.py       Telegram alert format and sending
  commands.py     /cover /cv /why /pause /resume /status
  cover.py, cv.py cover notes and tailored PDF CVs, with fact checks
  guard.py        removes hidden text and flags prompt injection in postings
  db.py           SQLite: seen jobs, scores, API usage
  sources/        one file per source
worker/worker.js  Cloudflare Worker: instant commands and the 2-hour schedule
tests/            pytest, with recorded API responses and real (anonymised) emails
```
