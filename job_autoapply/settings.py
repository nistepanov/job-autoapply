import os
import pathlib

from . import models


def _env(name: str, default: str) -> str:
    """Read a setting; an empty value counts as not set, so it cannot break a default."""
    value = os.environ.get(name, '').strip()
    return value if value else default



DATA_DIR = pathlib.Path(_env('DATA_DIR', 'data'))
DB_PATH = pathlib.Path(_env('DB_PATH', str(DATA_DIR / 'state.sqlite3')))
CV_LATEX_DIR = pathlib.Path(_env('CV_LATEX_DIR', str(DATA_DIR / 'cv_latex')))
CV_LATEX_COMMAND = _env('CV_LATEX_COMMAND', 'tectonic')
CV_LATEX_TIMEOUT_SECONDS = float(_env('CV_LATEX_TIMEOUT_SECONDS', '120'))
LLM_PROVIDER = models.LlmProvider(_env('LLM_PROVIDER', models.LlmProvider.CLAUDE_CLI))
# The claude CLI knows these model names; an API has no common names, so there LLM_MODEL must be set
_USES_CLAUDE_CLI = LLM_PROVIDER == models.LlmProvider.CLAUDE_CLI
LLM_MODEL = _env('LLM_MODEL', 'opus' if _USES_CLAUDE_CLI else '')
LLM_SCORE_MODEL = _env('LLM_SCORE_MODEL', 'haiku' if _USES_CLAUDE_CLI else LLM_MODEL)
LLM_MAIL_MODEL = _env('LLM_MAIL_MODEL', 'sonnet' if _USES_CLAUDE_CLI else LLM_MODEL)
LLM_COMMAND = _env('LLM_COMMAND', 'claude')
# The OpenAI-compatible API, for example https://api.openai.com/v1 or http://localhost:11434/v1
LLM_BASE_URL = _env('LLM_BASE_URL', '')
LLM_API_KEY = _env('LLM_API_KEY', '')
if not _USES_CLAUDE_CLI and not (LLM_MODEL and LLM_BASE_URL):
    raise ValueError("the openai_compatible provider needs LLM_MODEL and LLM_BASE_URL")
# The language of the one-line summary in a mail notification
MAIL_SUMMARY_LANGUAGE = _env('MAIL_SUMMARY_LANGUAGE', 'English')
LLM_TIMEOUT_SECONDS = float(_env('LLM_TIMEOUT_SECONDS', '300'))
MAX_SCORES_PER_RUN = int(_env('MAX_SCORES_PER_RUN', '100'))
MAX_LLM_FAILURES_IN_ROW = int(_env('MAX_LLM_FAILURES_IN_ROW', '3'))
SCORE_THRESHOLD = int(_env('SCORE_THRESHOLD', '50'))
MAX_PREPARES_PER_RUN = int(_env('MAX_PREPARES_PER_RUN', '10'))
MAX_HAND_OVERS_PER_RUN = int(_env('MAX_HAND_OVERS_PER_RUN', '5'))
FILES_RETENTION_DAYS = int(_env('FILES_RETENTION_DAYS', '14'))
REJECTED_DESCRIPTION_RETENTION_DAYS = int(_env('REJECTED_DESCRIPTION_RETENTION_DAYS', '30'))
ARBEITNOW_MAX_PAGES = int(_env('ARBEITNOW_MAX_PAGES', '5'))
ARBEITNOW_PAGE_PAUSE_SECONDS = float(_env('ARBEITNOW_PAGE_PAUSE_SECONDS', '1'))
GREENHOUSE_MAX_DETAILS_PER_BOARD = int(_env('GREENHOUSE_MAX_DETAILS_PER_BOARD', '50'))
LEVER_MAX_PAGES_PER_BOARD = int(_env('LEVER_MAX_PAGES_PER_BOARD', '20'))
MANATAL_MAX_PAGES_PER_BOARD = int(_env('MANATAL_MAX_PAGES_PER_BOARD', '1'))
MANATAL_REQUEST_PAUSE_SECONDS = float(_env('MANATAL_REQUEST_PAUSE_SECONDS', '1'))
WORKABLE_MAX_PAGES_PER_SEARCH = int(_env('WORKABLE_MAX_PAGES_PER_SEARCH', '3'))
WORKABLE_REQUEST_PAUSE_SECONDS = float(_env('WORKABLE_REQUEST_PAUSE_SECONDS', '1'))
WORKABLE_MAX_FORM_LOOKUPS_PER_RUN = int(_env('WORKABLE_MAX_FORM_LOOKUPS_PER_RUN', '30'))
ADZUNA_APP_ID = _env('ADZUNA_APP_ID', '')
ADZUNA_APP_KEY = _env('ADZUNA_APP_KEY', '')
ADZUNA_MAX_DAYS_OLD = int(_env('ADZUNA_MAX_DAYS_OLD', '7'))
ADZUNA_MAX_REQUESTS_PER_RUN = int(_env('ADZUNA_MAX_REQUESTS_PER_RUN', '5'))
DISCOVERY_MAX_BOARDS_PER_RUN = int(_env('DISCOVERY_MAX_BOARDS_PER_RUN', '300'))
DISCOVERY_REQUEST_PAUSE_SECONDS = float(_env('DISCOVERY_REQUEST_PAUSE_SECONDS', '1'))
DISCOVERY_HN_DAYS = int(_env('DISCOVERY_HN_DAYS', '60'))
DISCOVERY_RECHECK_DAYS = int(_env('DISCOVERY_RECHECK_DAYS', '30'))
RESOLVE_PAUSE_SECONDS = float(_env('RESOLVE_PAUSE_SECONDS', '1'))
MAX_RESOLVES_PER_RUN = int(_env('MAX_RESOLVES_PER_RUN', '100'))
DISCOVERY_MAX_RESOLVES = int(_env('DISCOVERY_MAX_RESOLVES', '1500'))
MAX_PAGE_BYTES = int(_env('MAX_PAGE_BYTES', str(2 * 1024 * 1024)))
JOBSPY_SITES = [
    site.strip()
    for site in _env('JOBSPY_SITES', 'indeed,glassdoor,linkedin,hellowork').split(',')
    if site.strip()
]
JOBSPY_RESULTS_PER_SEARCH = int(_env('JOBSPY_RESULTS_PER_SEARCH', '30'))
JOBSPY_HOURS_OLD = int(_env('JOBSPY_HOURS_OLD', '72'))
JOBSPY_TIMEOUT_SECONDS = float(_env('JOBSPY_TIMEOUT_SECONDS', '300'))
JOBSPY_PAUSE_SECONDS = float(_env('JOBSPY_PAUSE_SECONDS', '5'))
TELEGRAM_BOT_TOKEN = _env('TELEGRAM_BOT_TOKEN', '')
TELEGRAM_CHAT_ID = _env('TELEGRAM_CHAT_ID', '')
SUBMIT_MODE = models.SubmitMode(_env('SUBMIT_MODE', models.SubmitMode.DRY_RUN))
MAX_APPLICATIONS_PER_DAY = int(_env('MAX_APPLICATIONS_PER_DAY', '10'))
COMPANY_COOLDOWN_DAYS = int(_env('COMPANY_COOLDOWN_DAYS', '30'))
RUN_DEADLINE_SECONDS = float(_env('RUN_DEADLINE_SECONDS', '5400'))
MAX_SUBMIT_FAILURES_PER_JOB = int(_env('MAX_SUBMIT_FAILURES_PER_JOB', '3'))
MAX_SUBMITS_PER_RUN = int(_env('MAX_SUBMITS_PER_RUN', '10'))
GMAIL_IMAP_USER = _env('GMAIL_IMAP_USER', '')
# Google shows app passwords in groups of four with spaces
GMAIL_APP_PASSWORD = _env('GMAIL_APP_PASSWORD', '').replace(' ', '')
EMAIL_CODE_TIMEOUT_SECONDS = float(_env('EMAIL_CODE_TIMEOUT_SECONDS', '180'))
ASSIST_WAIT_SECONDS = float(_env('ASSIST_WAIT_SECONDS', '300'))
# Some forms upload a file in the background; the form is not sent before the upload ends
FORM_UPLOAD_TIMEOUT_SECONDS = float(_env('FORM_UPLOAD_TIMEOUT_SECONDS', '60'))
AUTO_SUBMIT_SOURCES = [source.strip() for source in _env('AUTO_SUBMIT_SOURCES', '').split(',') if source.strip()]
# Experimental solver settings are separate from live form submission.
CAPTCHA_SOLVER = _env('CAPTCHA_SOLVER', 'off').strip().lower()
CAPTCHA_SOLVER_MAX_ATTEMPTS = int(_env('CAPTCHA_SOLVER_MAX_ATTEMPTS', '3'))
CAPTCHA_2CAPTCHA_API_KEY = _env('CAPTCHA_2CAPTCHA_API_KEY', '')
CAPTCHA_2CAPTCHA_BASE_URL = _env('CAPTCHA_2CAPTCHA_BASE_URL', 'https://2captcha.com')
# Folder of the profile, CV and answers; unset means the data folder. The assist command keeps its copy of the state elsewhere.
_inputs_dir = _env('INPUTS_DIR', '')
INPUTS_DIR = pathlib.Path(_inputs_dir) if _inputs_dir else None
# The phone flow is on only when both the public address and the secret are set
PHONE_ASSIST_BASE_URL = _env('PHONE_ASSIST_BASE_URL', '')
PHONE_ASSIST_SECRET = _env('PHONE_ASSIST_SECRET', '')
PHONE_ASSIST_PORT = int(_env('PHONE_ASSIST_PORT', '8090'))
# The extension presses Submit itself when it filled the whole plan; the person still solves the captcha
AUTOFILL_SUBMIT_ENABLED = _env('AUTOFILL_SUBMIT_ENABLED', 'false').lower() == 'true'
# The person's name in the file names that employers see, such as CV_Jane_Doe.pdf; empty keeps cv.pdf
CANDIDATE_NAME = _env('CANDIDATE_NAME', '')
