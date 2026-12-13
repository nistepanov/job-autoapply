# Server setup

The pipeline runs once a day as a systemd timer, under its own user, with a memory limit,
because the server also runs other services.

One-time setup (as root):

1. Create the user and folder: `useradd --create-home jobs` and `mkdir -p /opt/job-autoapply`.
2. Copy the repo to `/opt/job-autoapply` (without `.venv`, `.work`), and `data/` with
   `profile.yaml`, `cv.md`, `answers.md`, `projects.md` (optional: longer project descriptions), `form_answers.yaml`,
   `secrets.env`.
   `chown -R jobs:jobs /opt/job-autoapply` and `chmod 600 /opt/job-autoapply/data/secrets.env`.
   Start from the files in `examples/`; the comments in `examples/profile.yaml` explain each key.
3. As user `jobs`: install uv (and the Claude Code CLI for the default LLM provider), then in `/opt/job-autoapply` run
   `uv sync --frozen` and `uv run playwright install chromium`.
   As root: `/opt/job-autoapply/.venv/bin/playwright install-deps chromium` (system libraries;
   root has no `uv`).
4. Optional: `tectonic`, the LaTeX compiler for the CV PDF. To install it, download the static binary of the
   latest release from https://github.com/tectonic-typesetting/tectonic/releases to
   `/usr/local/bin/tectonic` and `chmod +x` it. Copy the CV template folder (`main.tex`,
   `resume.cls`, `pin.png`) to `/opt/job-autoapply/data/cv_latex`. Without tectonic the
   tool falls back to the Chromium PDF. The first run downloads LaTeX packages, so the
   server needs internet access for it.
5. Create `secrets.env` from `deploy/secrets.env.example`; the template marks what is required. Personal settings
   (`SUBMIT_MODE`, `AUTO_SUBMIT_SOURCES`, ...) go to the same file, so the unit files stay generic. For the e-mail
   code step of Greenhouse, IMAP must be on in the Gmail account; without the `GMAIL_*` values such jobs fail with
   "e-mail code needed" and wait for a retry. `EMAIL_CODE_TIMEOUT_SECONDS` (default 180) is optional.
6. Copy `job-autoapply.service` and `job-autoapply.timer` to `/etc/systemd/system/`,
   then `systemctl daemon-reload && systemctl enable --now job-autoapply.timer`.

Run once by hand: `systemctl start job-autoapply.service`; logs: `journalctl -u job-autoapply -e`.

## Teamtailor

Teamtailor career sites are read from their public RSS feed. Add the boards once with
`python -m job_autoapply add-teamtailor-boards` (it adds a built-in list of account names; add more with
`--name <account>`, repeatable). The command follows the redirect of `<account>.teamtailor.com` to the career host and
skips a name whose feed does not answer. The form is the job link plus `/applications/new`. Career sites use their own
domains, so the form host check accepts the host of the requested link instead of a fixed list; a redirect to another host
is still refused. The reader and the fill never touch hidden inputs: the page's own script sets the anti-spam fields
(`city`, `verify_token`, `ctoken`), so the page must run its scripts. Teamtailor is sent by the server only if it is in
`AUTO_SUBMIT_SOURCES` (set in `secrets.env`). The upload widget sends the CV with a script, so the form waits until
the "Uploading…" label is gone (at most `FORM_UPLOAD_TIMEOUT_SECONDS`) before it can be sent.

## Factorial, Manatal, Pinpoint, Breezy HR

Four more job systems whose public form has no account and no captcha at load. Each is a job source and a form source.
Add their boards once with the generic command, one source at a time:
`python -m job_autoapply add-boards --source <factorial|manatal|pinpoint|breezy> deploy/seed_boards/<source>.txt`
(add more names with `--name <name>`, repeatable). A name is kept only if the board answers. The files hold the account
names: the subdomain for Factorial, Pinpoint and Breezy HR, the career page name for Manatal. Boards also come from
leads: an aggregator job that redirects to a job page of one of these systems becomes a board. Board discovery from
Hacker News does not cover them.

Notes: Factorial has no list API, so the career site page is read and each new job that passes the cheap rules costs one
more request; Breezy HR works the same way. Manatal reads at most `MANATAL_MAX_PAGES_PER_BOARD` (default 1) pages of 100 jobs of a
board and waits `MANATAL_REQUEST_PAUSE_SECONDS` (default 1) before each request: the site blocks an address that sends
about a hundred requests in a minute. A Pinpoint account can switch on a captcha for its forms; such a form goes to the manual queue after the click.
The server prepares, fills and sends only the sources in `AUTO_SUBMIT_SOURCES`. Turn a source on while
`SUBMIT_MODE=dry_run`: add it to the list, and the next run prepares and fills its forms but sends nothing. Switch to
`auto` when the fills look right. Do not run `submit` with a shorter list: every prepared job of a source that is
not on it is handed over to you.

## Assisted apply from the laptop (Ashby, Lever, Workable)

The server sends only the form sources in `AUTO_SUBMIT_SOURCES`, set in `secrets.env` (for example
`greenhouse,teamtailor,breezy,manatal`); Greenhouse needs the
`GMAIL_*` secrets for its e-mail code. Ashby, Lever and Workable show a captcha after every submit, so the server does
no LLM work for them by default: right after scoring it hands the best ones to you (at most `MAX_HAND_OVERS_PER_RUN`,
default 5, one per company), and they go to the manual queue. The Telegram report lists them under "Apply by hand" with the link of
each. Apply from the link, or send them from your laptop in a visible browser, where you solve the captcha yourself.
A Greenhouse form that shows a visible challenge after the click also goes to the manual queue.

One-time on the laptop (in the repo): `uv sync` and `uv run playwright install chromium`. Keep `data/profile.yaml`,
`data/cv.md`, `data/answers.md`, `data/projects.md`, `data/form_answers.yaml` and `data/secrets.env` there (the LLM settings are needed).
You need `ssh`/`rsync` access to the server and `sudo -u jobs` there.

Run: `scripts/assist.sh` (or `scripts/assist.sh --limit 5`). Set `ASSIST_SERVER` to the ssh host of the server first.
It stops if the server run is active, copies `state.sqlite3` and `applications/` into `data/assist/`, opens the window,
fills each form, clicks submit and waits up to `ASSIST_WAIT_SECONDS` (default 300) while you solve the captcha. Then it
copies the new records up and runs `python -m job_autoapply import-applications <file>` on the server as user `jobs`.
Do not close the window before the confirmation appears. If the import step fails, run it again later: the file is
`data/assist/export.json` and importing twice is safe.

## Autofill in your own browser (Ashby, Lever, Workable)

These career sites refuse a form sent from the server's automated browser, even when you solved the captcha. So the
night run prepares the best captcha jobs (CV, letter, saved form plan), and a Chrome extension on your laptop fills the
form for you. You solve the captcha. The report line of each hand-over has an "autofill" link. The list title has a
"review and open" link: a page with all waiting jobs, where you remove the ones you do not want and open the rest.

It needs the same two settings as the phone server: `PHONE_ASSIST_SECRET` and `PHONE_ASSIST_BASE_URL`, both in
`secrets.env` (see the next section, also for the tunnel). The phone server must run, because it gives the answers to the extension.

Build and load the extension on the laptop:

1. `uv run python -m job_autoapply build-extension extension --base-url https://example.org/apply` (the address is the
   public address; it can be left out when `PHONE_ASSIST_BASE_URL` is set). The folder is not committed.
2. In Chrome open `chrome://extensions`, turn on Developer mode, press "Load unpacked" and choose the folder.
3. After you rebuild it (a new version of the repo or a new address), press the reload button of the extension.

Then tap the autofill link of a job in the Telegram report on the laptop. The page opens, the extension fills it and
shows a banner with the number of filled fields and the required fields that are left for you. Solve the captcha and
press Submit. When the confirmation appears, the extension tells the server, which records the job as sent, deletes its
files and sends a short Telegram line. The tab then closes. If the confirmation is not recognised, press "I sent it" in
the banner.

To send with one action per form, put `AUTOFILL_SUBMIT_ENABLED=true` in `secrets.env` and restart the phone server.
The extension then presses Submit itself when every planned answer went in, and you only solve the captcha. Open the
"review and open" link, remove the jobs you do not want with ✕ and press "Open the forms". The forms open in tabs, and
each one starts when you open its tab. A form with a missing answer still waits for you to press Submit.

## Phone server

With this on, the night run prepares the top captcha jobs fully (CV, letter, form plan), and the phone server gives
the answers to the autofill extension above. Without the two settings below, nothing of this runs.

One-time setup (as root):

1. Put `PHONE_ASSIST_SECRET=<long random string>` in `/opt/job-autoapply/data/secrets.env`. Links are signed with it.
2. Put the public address in the same file: `PHONE_ASSIST_BASE_URL=https://example.org/apply`. The night run and the
   phone server both read it, so they make the same links.
   The path part (`/apply`; it can be empty for a host such as `https://apply.example.org`) is the prefix that the tunnel forwards unchanged.
3. Copy `job-autoapply-phone.service` to `/etc/systemd/system/`, then
   `systemctl daemon-reload && systemctl enable --now job-autoapply-phone.service`.
4. Make the tunnel or reverse proxy forward everything under `<prefix>` to `127.0.0.1:8090` (the phone server), with TLS
   and the path unchanged.

Optional setting: `PHONE_ASSIST_PORT` (8090). Logs: `journalctl -u job-autoapply-phone -e`.

## Disk use

Job files (`data/applications`) are deleted after the run's zip reaches Telegram (sent jobs only), and any folder whose
newest file is older than `FILES_RETENTION_DAYS` (default 14) is deleted at the start of each run. At the same start,
the description of a rejected job older than `REJECTED_DESCRIPTION_RETENTION_DAYS` (default 30) is emptied, and the
database is compacted when a fifth or more of its pages are free.


## Board discovery (nightly)

`python -m job_autoapply discover-boards` finds new company boards and adds those that have at least one job passing the
profile rules. It sends nothing and does not call the LLM. Install the timer (as root):
`cp job-autoapply-discovery.service job-autoapply-discovery.timer /etc/systemd/system/`, then
`systemctl daemon-reload && systemctl enable --now job-autoapply-discovery.timer`. It runs at 01:00 UTC, and the service
stops after 55 minutes, so it ends before the night run at 02:00 UTC. It takes the same lock as the night run: if the
night run is active, the discovery ends quietly. Logs: `journalctl -u job-autoapply-discovery -e`.

Sources: the public Common Crawl URL index (often down; a failure is logged and skipped) and recent Hacker News
comments. Companies that hire now post there, and the comments name Greenhouse boards and Teamtailor accounts. Greenhouse
slugs from both sources are checked; Teamtailor account names are added as boards through their career host. With a slug
file (`python -m job_autoapply discover-boards slugs.txt`) only the file is used.

A checked name is skipped for `DISCOVERY_RECHECK_DAYS` (default 30) and then checked again, because a company can post a
fitting job later. Checked names are listed with their date in `data/discovery_checked.txt` (Greenhouse slugs) and
`data/discovery_teamtailor_checked.txt` (Teamtailor names); delete a file to check everything again.

After the board checks the run also looks up the employer boards of waiting aggregator leads, newest first, up to
`DISCOVERY_MAX_RESOLVES` (default 1500). The night run does the same with `MAX_RESOLVES_PER_RUN` (default 100). Newest
first, because fresh jobs matter most and old leads that keep failing must not block the queue. The discovery job
resolves leads too because it has its own time, and the night run keeps its time for scoring and forms.

Settings: `DISCOVERY_MAX_BOARDS_PER_RUN` (default 300, for Greenhouse slugs and for Teamtailor names, each),
`DISCOVERY_REQUEST_PAUSE_SECONDS` (default 1), `DISCOVERY_HN_DAYS` (default 60, how far back to read comments),
`DISCOVERY_RECHECK_DAYS`, `DISCOVERY_MAX_RESOLVES`. A run checks a capped number of new names, so the work goes in chunks
over several nights.


## Mail watch (every 30 minutes)

`python -m job_autoapply check-mail` reads the new Gmail inbox mail (the last 14 days), asks the LLM which mails
matter, and sends one Telegram message for each mail from a real person (HR, a recruiter, a hiring manager) or about
the next step of an application. It needs `GMAIL_IMAP_USER` and `GMAIL_APP_PASSWORD` in `secrets.env`; the model is
`LLM_MAIL_MODEL`. Install the timer (as root):
`cp job-autoapply-mail.service job-autoapply-mail.timer /etc/systemd/system/`, then
`systemctl daemon-reload && systemctl enable --now job-autoapply-mail.timer`. It has its own lock, so two checks never
overlap, and it ends quietly while the night run is active, so it never makes the night run skip.
Logs (counts only, never mail text): `journalctl -u job-autoapply-mail -e`.
