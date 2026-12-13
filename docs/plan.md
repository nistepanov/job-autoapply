# Plan

Each step ends with green tests and a working command. Steps 1–6 give a full
dry-run. Steps 7–8 add real sending and the server.

1. **Skeleton.** Python project managed with uv. Settings from environment
   variables. Load `data/profile.yaml`, `data/cv.md`, `data/answers.md`.
   SQLite state: jobs already seen, applications, last application date per
   company.
2. **Collectors.** Greenhouse and Ashby job-board APIs. One common job model:
   company, title, location, description, apply URL. Tests run on saved API
   responses, not on the network.
3. **Rule filter.** Role, level, location, salary per location when the job
   states it, visa sponsorship, stop words. Only new jobs pass.
4. **Scorer.** Claude Opus 5.5 through the `claude` CLI (`-p`, JSON
   schema): score 0–100, reason, red flags. One call per job, one job at a
   time.
5. **Prepare.** For jobs above the threshold: tailored CV (Markdown → PDF)
   and a cover letter. A second check compares the tailored CV with the source
   CV and rejects it if it adds facts: companies, numbers, skills, dates.
6. **Telegram report.** (done) After each run: sent, waiting for the person, skipped
   with the reason. Files attached for dry-run.
7. **Submit.** (done: dry run and auto, with limits) Playwright fills the Greenhouse, Ashby or Lever form. Dry-run takes a
   screenshot and stops before Send. Auto mode clicks Send, but only within
   the limits: 10 a day, one per company in 30 days. A required question
   without an answer → manual queue.
8. **Server.** (done) systemd service and timer on the server, with a memory limit,
   a run deadline and a lock against two runs at once. Secrets in an env file on the server only.

9. **Stats.** (done) Command `stats` and a block in every Telegram report: how many
   applications were sent in total, today and this week, per company, and by
   status (sent, waiting for the person, failed). Data comes from the
   applications table that step 7 adds.
10. **Job boards.** Collectors for boards that list many companies, first
   Arbeitnow (public API), then Relocate.me if it can be read without
   scraping. Jobs from boards go through the same filter and scorer.
   Done: Lever collector, board discovery, Arbeitnow and Adzuna collectors,
   scraped sites (Indeed, Glassdoor, LinkedIn, HelloWork) and turning
   aggregator jobs into company board jobs. Relocate.me is not started.

Later: Picnic HTML collector, LinkedIn outreach drafts, more companies.

## Cost

LLM calls run on the owner's Claude subscription through the CLI, so there is
no cost per call. They use the same limits as the owner's own work.
