# job-autoapply

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A job search that runs by itself every night on a small server. It finds jobs that match your profile, scores
each one against your CV with an LLM, writes a CV and a cover letter for the best ones, and fills their application
forms. It sends simple forms automatically within strict limits. For assisted applications, a Chrome extension
fills the form on your laptop, and you solve the captcha and press Submit. After every run you get a short
report in Telegram.

## Rules the tool always follows

- **No invented facts.** The tailored CV, the letter and the form answers use only facts from your files. A second
  check compares them with your files and rejects any new company, number, skill or date.
- **Dry run first.** By default the tool fills forms but sends nothing. You switch on real sending yourself.
- **Limits.** At most 10 applications a day, at most one per company in 30 days, and only jobs above a score
  threshold. All three are settings.
- **No LinkedIn automation.** LinkedIn is read only as a job source through public search pages; the tool never logs
  in and never sends messages there.
- **Your data stays private.** Your CV, answers, profile, secrets and the job database live in `data/`, which is
  git-ignored.

## How it works

```mermaid
flowchart LR
    sites("🌐 Job sites") --> server("🖥️ Your server<br/>runs every night")
    server <--> llm("🧠 LLM")
    server --> forms("📝 Simple forms<br/>sent for you")
    server --> telegram("📨 Telegram<br/>report")
    telegram --> you("💻 You + Chrome<br/>captcha forms")
    classDef step fill:#eef2ff,stroke:#6366f1,color:#1e1b4b
    classDef you fill:#ecfdf5,stroke:#10b981,color:#064e3b
    classDef outside fill:#f8fafc,stroke:#94a3b8,color:#0f172a
    classDef done fill:#fef9c3,stroke:#ca8a04,color:#422006
    class server,llm step
    class you,telegram you
    class sites outside
    class forms done
```

The night run reads jobs, asks the LLM, fills and sends simple forms, and reports to Telegram. It also reads e-mail
codes from Gmail. The autofill server gives the prepared answers to the Chrome extension for forms with a captcha.

Three schedules run on the server (systemd timers, times in UTC):

| When | What |
|---|---|
| 01:00 | **Board discovery.** Finds new company job boards in recent Hacker News comments that link a Greenhouse or Teamtailor board, and in the Common Crawl index. No LLM. |
| 02:00 | **Night run.** The main pipeline below. It starts up to 30 minutes later, at a random time. After 90 minutes it starts no new LLM calls and no new forms; systemd stops it after 2 hours. |
| every 30 min | **Mail watch.** Reads new Gmail mail and tells you in Telegram when a real person from the hiring side writes to you. Job board noise and rejections stay quiet. |

The night run:

```mermaid
flowchart LR
    collect("🔎 Collect<br/>new jobs") --> filter("🧹 Filter<br/>rules, company size,<br/>LLM score")
    filter --> route{"Application route"}
    route -- Server --> prepare("✍️ CV, letter,<br/>form answers") --> send("🤖 Fill and send")
    route -- Assisted --> handover("🧩 Ready for<br/>the extension")
    send --> report("📨 Report")
    handover --> report
    classDef step fill:#eef2ff,stroke:#6366f1,color:#1e1b4b
    classDef you fill:#ecfdf5,stroke:#10b981,color:#064e3b
    classDef outside fill:#f8fafc,stroke:#94a3b8,color:#0f172a
    class collect,filter,prepare,send step
    class handover,report you
    class route outside
```

1. **Collect.** Reads new jobs from company job boards and from aggregators (see "Job sources").
2. **Filter by rules.** Title words, location, salary per location, excluded companies. Rules are cheap, so they run
   before the LLM.
3. **Check the company size.** The LLM estimates the size of each new company once and remembers it. All jobs of a
   company below your minimum are rejected before scoring, so small companies cost no scores. An unknown size
   counts as too small. At most 200 new companies are asked per run; the others wait.
4. **Score.** The LLM scores each job from 0 to 100 against your CV and says why. Where you need a visa, it also looks
   for a clear "no visa sponsorship" sentence and rejects the job. A job below the threshold stops here.
5. **Hand over captcha jobs.** Jobs on Ashby, Lever and Workable always show a captcha. The best of them go to the
   "Apply by hand" list of the report. With the autofill settings, they also get a CV, a letter and a form plan, and
   their report line has an autofill link for the Chrome extension.
6. **Prepare.** For the best jobs of the form systems in `AUTO_SUBMIT_SOURCES`, the LLM tailors the CV (one page) and writes a cover letter. It also plans
   the answers to every form field: fixed facts come from `form_answers.yaml`, open questions are written from your
   CV, answers and projects. Each text passes the fact check.
7. **Submit.** A headless Chromium fills the prepared forms. In `dry_run` mode it stops before the last click; in
   `auto` mode it sends them. A required question without an answer or an unknown form moves the job to you.
8. **Report.** One Telegram message: what was sent, what waits for you (with autofill links), what failed and why,
   and totals. A zip with the CVs, letters and form answers of the run follows as a reply.

Locations marked as `priority` in the profile go first in steps 5 and 6, before jobs with a higher score elsewhere.

### Job sources

- **Company job boards:** Greenhouse, Ashby, Lever, Workable, Teamtailor, Factorial, Manatal, Pinpoint and Breezy HR.
  Boards come from your profile, from board discovery and from aggregator jobs that lead to a company board.
- **Aggregators:** Arbeitnow (no key), Adzuna (free key, personal use only) and the public search pages of Indeed,
  Glassdoor, LinkedIn and HelloWork (through the `python-jobspy` library). Adzuna searches only the profile
  locations with a `country_code`. The search pages work only for `nl`, `de`, `es`, `fr` and `gb` (HelloWork: `fr`).
  An aggregator job often links only to the aggregator, and some aggregators block servers. Then the tool looks for
  the company board on Greenhouse, Lever and Ashby by the company name. A board counts only if it has a job with the
  same title.

### Which forms the server fills

The form system and `AUTO_SUBMIT_SOURCES` determine which applications the server handles.

| Form system | What happens |
|---|---|
| Greenhouse, Teamtailor, Breezy HR, Manatal | Prepared and filled by the server when listed in `AUTO_SUBMIT_SOURCES`, and sent in `auto` mode. Greenhouse also needs the Gmail settings for its e-mail code. |
| Ashby, Lever, Workable | Always a captcha. Prepared for the Chrome extension; you solve the captcha, and the extension can press Submit. |
| Factorial, Pinpoint | The same, but not tested on live forms yet. Until you list them, their jobs wait. |

Switch on a new form system while `SUBMIT_MODE=dry_run`: add it to `AUTO_SUBMIT_SOURCES`, and the next run prepares
and fills its forms but sends nothing. Check the screenshots and answers in the report zip before you switch to `auto`.

## How form filling works

There is no API for sending applications: the submit APIs of the job systems need the company's own key. So the tool
works like a person. It opens the real HTML page of the form in a browser, reads the fields, and fills them. Only the
form link and the "application sent" check know about a specific job system; the reading and the filling are the same
for all of them.

**On the server**, with Playwright and a headless Chromium:

```mermaid
flowchart LR
    open("🌐 Open the<br/>form page") --> read("🔍 Read the fields<br/>labels, types, options")
    read --> plan("🧠 LLM plans<br/>an answer per field")
    plan --> check("✅ Check<br/>facts and rules")
    check --> fill("⌨️ Fill the fields,<br/>upload the PDFs")
    fill --> send("📤 Send<br/>or stop in dry run")
    classDef step fill:#eef2ff,stroke:#6366f1,color:#1e1b4b
    classDef outside fill:#f8fafc,stroke:#94a3b8,color:#0f172a
    classDef done fill:#fef9c3,stroke:#ca8a04,color:#422006
    class open,read,fill step
    class plan,check outside
    class send done
```

- The LLM gets the fields, your form answers, the CV, the letter and the job text. It returns one action per field:
  type, select, tick, upload or skip.
- The code drops an action that does not fit its field, never ticks a "no AI was used" box, and fact-checks every
  typed text.
- A required field that stays empty sends the job to you.
- If a captcha appears after the click, the report lists the job for assisted completion. The browser does
  not send the filled form screenshot to a solver or click Submit again.
- In `auto` mode the tool clicks Send, types an e-mail code from Gmail when the form asks for one, and waits for the
  confirmation. In `dry_run` mode it takes a screenshot and stops before Send.

**In your browser** (assisted applications). The career sites of Ashby, Lever and Workable refuse a form sent from the
server's browser, even when a person solved the captcha. So the night run prepares everything, and a Chrome extension
fills the form in your own browser. The extension fills the fields; you solve the captcha and press Submit. With
`AUTOFILL_SUBMIT_ENABLED=true` the extension presses Submit itself when every planned answer went in, so you only solve
the captcha. The "review and open" link of the report shows the waiting jobs with links to their postings. Remove the
ones you do not want with ✕: they never come back. "Open the forms" then opens the rest, each in its own tab. A form
starts when you open its tab, and its tab closes after the send is recorded, so the next form shows.

```mermaid
flowchart LR
    link("📨 Link in<br/>the report") --> page("🌐 The form opens<br/>in your Chrome")
    page --> fill("🧩 The extension<br/>fills the fields")
    fill --> you("🙋 You solve<br/>the captcha")
    you --> saved("✅ The server<br/>marks it sent")
    classDef step fill:#eef2ff,stroke:#6366f1,color:#1e1b4b
    classDef you fill:#ecfdf5,stroke:#10b981,color:#064e3b
    classDef done fill:#fef9c3,stroke:#ca8a04,color:#422006
    class link,page,fill step
    class you you
    class saved done
```

The extension finds a field by the label you see, not by its id, because its browser shows the page with other ids
than the server's browser. It types with the page's own events, so React forms accept the value. If it misses a
confirmation, press "I sent it" in the banner.

## What you need

| What | Why | Required |
|---|---|---|
| A Linux server with systemd that is always on | Runs the timers. 1 CPU, 1 GB of RAM with some swap and a few GB of free disk are enough: every service has a memory limit, and only one browser page is open at a time. | yes |
| An LLM | Scores jobs and writes the texts. Pick one with `LLM_PROVIDER` (see "Choose the LLM"). | yes |
| A Telegram bot | Reports and notifications. Create a bot with @BotFather, send `/start` to it, then run `scripts/telegram_chat_id.sh` to find your chat id. | yes |
| A Gmail account with IMAP and an app password | The e-mail code step of Greenhouse forms and the mail watch. Without it, such forms wait and the mail watch does not run. | no |
| An Adzuna app id and key | One more job source (free at developer.adzuna.com). | no |
| A public HTTPS address for the server | The Chrome extension gets its form answers from the server through it. A Cloudflare tunnel or a reverse proxy works. | for captcha forms |
| Chrome on your laptop | Runs the autofill extension. | for captcha forms |
| `tectonic` and a LaTeX CV template | Prints the CV PDF in a LaTeX layout. The template must be a `main.tex` built with the `rSection` and `rSubsection` environments of the "Medium Length Professional CV" template from LaTeXTemplates.com. Without them, or with another template, the CV is printed from Markdown with Chromium. | no |

## Your files

All personal input lives in `data/`. `examples/` has a full set for a fictional person: copy it and change every file.

| File | What it holds |
|---|---|
| `profile.yaml` | What you look for: roles, title words and stop words, locations with minimum salary, visa needs and priority, the minimum company size, excluded companies, companies to watch. |
| `cv.md` | Your CV in Markdown. The source of all facts. |
| `answers.md` | Your answers to common application questions, in your own words. |
| `projects.md` | Longer descriptions of your projects (optional). The letter and the open form answers take details from it. |
| `form_answers.yaml` | Fixed form facts: name, e-mail, phone, links, city, notice period, visa needs, language levels, and so on. |
| `secrets.env` | Tokens and personal settings. Start from `deploy/secrets.env.example`. |
| `cv_latex/` | Your LaTeX CV template with `main.tex` (optional). |

The more facts `answers.md`, `projects.md` and `form_answers.yaml` hold, the fewer jobs wait for you: the tool sends a
form only when it can answer every required question from your files.

## Getting started

Try it on your own computer first. It needs Linux or macOS, Python 3.11+, [uv](https://docs.astral.sh/uv/) and an
LLM (see "Choose the LLM").

1. Install the dependencies and the browser:

   ```
   uv sync
   uv run playwright install chromium
   ```

2. Copy the example inputs and replace them with your own data:

   ```
   mkdir data && cp examples/* data/
   ```

3. Create `data/secrets.env` from `deploy/secrets.env.example`. Fill in the LLM settings and the Telegram bot token
   and chat id.
4. Run `scripts/run.sh`. The first run collects jobs, so it takes a while. Check the report in Telegram and the files
   in `data/applications/`.

`SUBMIT_MODE=dry_run` is the default: the forms of the systems in `AUTO_SUBMIT_SOURCES` are filled but not sent. Keep
that list for the dry runs: a system that is not on it gets no CV, no letter and no form. Read the CVs, letters and
form answers of a few runs. Then change only `SUBMIT_MODE` to `auto`.

Then move it to a server: `deploy/README.md` has the steps for the user, the folders, the systemd units, the
extension and the tunnel.

## Main settings

Set them in `data/secrets.env`. Durations are in seconds. The full list with defaults is in
`job_autoapply/settings.py`.

| Setting | Default | Meaning |
|---|---|---|
| `SUBMIT_MODE` | `dry_run` | `auto` sends forms for real, within the limits. |
| `AUTO_SUBMIT_SOURCES` | empty | Form systems the server prepares and fills, and sends in `auto` mode; comma-separated, for example `greenhouse,teamtailor`. |
| `SCORE_THRESHOLD` | 50 | The lowest score that gets a CV and a letter. |
| `MAX_APPLICATIONS_PER_DAY` | 10 | Sent applications per day. |
| `COMPANY_COOLDOWN_DAYS` | 30 | Days between two applications to one company. |
| `MAX_SCORES_PER_RUN` | 100 | Jobs scored per run. |
| `MAX_PREPARES_PER_RUN` | 10 | Jobs prepared (CV, letter, form) per run. |
| `MAX_HAND_OVERS_PER_RUN` | 5 | Captcha jobs prepared for you per run. |
| `LLM_PROVIDER`, `LLM_MODEL`, ... | `claude_cli` | The LLM; see "Choose the LLM". |
| `MAIL_SUMMARY_LANGUAGE` | English | The language of the one-line mail summary in Telegram. |
| `PHONE_ASSIST_BASE_URL`, `PHONE_ASSIST_SECRET` | empty | The public address of the server and the key that signs the autofill links. Both are needed for the extension. |
| `AUTOFILL_SUBMIT_ENABLED` | false | The extension presses Submit when every planned answer went in. You still solve the captcha. |
| `CANDIDATE_NAME` | empty | Your name in the CV and cover letter file names that employers get, such as `CV_Jane_Doe.pdf`. Empty keeps `cv.pdf`. |

Each LLM call uses your subscription limits or costs money, so raise the per-run limits slowly.

## Choose the LLM

All LLM calls go through one small layer, so the provider is a setting. Every call asks for a JSON answer that
follows a schema, so the model must support structured output.

**`LLM_PROVIDER=claude_cli`** (default). The tool runs the `claude` CLI (Claude Code) in print mode with your Claude
subscription (Pro or Max). There is no cost per call, but the calls share the subscription limits with your own
Claude use: a run that starts after heavy use of the same account scores nothing. Run `claude setup-token` and put the
token into `CLAUDE_CODE_OAUTH_TOKEN`. Do not set `ANTHROPIC_API_KEY`: with it, the CLI bills the API instead.

**`LLM_PROVIDER=openai_compatible`**. Any chat completions API in the OpenAI format: OpenAI, OpenRouter, Gemini,
Mistral, the Anthropic API, or a local server such as Ollama, vLLM or LM Studio. Set `LLM_BASE_URL` (for example
`https://api.openai.com/v1` or `http://localhost:11434/v1`), `LLM_API_KEY` (leave it empty for a local server
without keys) and `LLM_MODEL`.

| Setting | Default with `claude_cli` | Default with `openai_compatible` | Used for |
|---|---|---|---|
| `LLM_MODEL` | `opus` | none, required | The CV, the letter, the form answers, the company size. Pick a strong model. |
| `LLM_SCORE_MODEL` | `haiku` | `LLM_MODEL` | Scoring, the most calls. A cheap model is fine. |
| `LLM_MAIL_MODEL` | `sonnet` | `LLM_MODEL` | Sorting the mail. |
| `LLM_COMMAND` | `claude` | not used | The CLI command. |
| `LLM_TIMEOUT_SECONDS` | 300 | 300 | One call. |

A wrong provider name, or `openai_compatible` without `LLM_MODEL` and `LLM_BASE_URL`, stops the start at once. A rate
limit (HTTP 429) of the API stops the LLM work of the run, like the subscription limit of the CLI.

## Commands

Run them with `uv run python -m job_autoapply <command>`. Load the settings first: `set -a; . data/secrets.env; set +a`.
On the server, run them as the service user.

| Command | What it does |
|---|---|
| `run` | The night run. `scripts/run.sh` runs it with `data/secrets.env`. |
| `stats` | Sent totals, counts per status and the list of sent applications. |
| `submit` | Only the submit step for the prepared jobs, for example `submit --mode dry_run`. |
| `discover-boards` | Board discovery. |
| `add-boards`, `add-teamtailor-boards` | Add company boards from a list of names (`deploy/seed_boards/`). |
| `check-mail` | One mail check. |
| `phone-server` | The small web server that gives form answers to the extension. |
| `build-extension` | Builds the Chrome extension for your server address. |
| `assist`, `import-applications` | The older way to send captcha forms from the laptop (`scripts/assist.sh`). |

## More

- Server setup, the extension and the tunnel: `deploy/README.md`.
- How each part works and why: `.agents/job-autoapply_impl_guide.md`.
- Tests: `uv run pytest -q`. They use saved pages and fakes and need no network, except the browser tests, which
  need the Playwright Chromium.

Respect the terms of each site. Keep the limits low: each application goes to a real person.
