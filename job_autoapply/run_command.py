import collections.abc
import datetime
import itertools
import logging
import pathlib

try:
    import resource
except ModuleNotFoundError:  # Windows
    resource = None

import attr
import httpx

from . import (
    applications,
    ats_forms,
    autofill,
    collectors,
    company_size,
    email_code,
    fact_check,
    form_browser,
    job_filter,
    leads,
    llm,
    models,
    pdf,
    phone_link,
    run_deadline,
    safe_log,
    scorer,
    settings,
    store,
    submit_command,
    tailor,
)

log = logging.getLogger(__name__)

WAITING_STATUSES = (
    models.ApplicationStatus.MANUAL,
    models.ApplicationStatus.FAILED,
    models.ApplicationStatus.UNCONFIRMED,
)


NEW_COMPANIES_WINDOW = datetime.timedelta(days=1)

APPLIED_STATUSES = (models.ApplicationStatus.FILLED, models.ApplicationStatus.SENT)

SERVER_SENDS_FORM_RANK = 0
PERSON_SENDS_FORM_RANK = 1
NO_KNOWN_FORM_RANK = 2


@attr.s(kw_only=True, auto_attribs=True)
class ScoredJob:
    score: int
    company: str
    title: str


@attr.s(kw_only=True, auto_attribs=True)
class PreparedJob:
    score: int
    company: str
    title: str
    files_dir: pathlib.Path


@attr.s(kw_only=True, auto_attribs=True)
class ManualJob:
    company: str
    title: str
    reason: str
    apply_url: str
    signed_link: str | None = None
    job_key: str | None = None


@attr.s(kw_only=True, auto_attribs=True)
class RunSummary:
    new_count: int = 0
    rejected_count: int = 0
    scored: list[ScoredJob] = attr.Factory(list)
    rejected_after_scoring: list[str] = attr.Factory(list)
    pending_count: int = 0
    prepared: list[PreparedJob] = attr.Factory(list)
    manual: list[ManualJob] = attr.Factory(list)
    unsupported: list[ManualJob] = attr.Factory(list)
    hand_overs: list[ManualJob] = attr.Factory(list)
    new_lead_count: int = 0
    resolved: leads.ResolveResult = attr.Factory(leads.ResolveResult)
    new_by_source: dict[str, int] = attr.Factory(dict)
    new_companies_by_source: dict[str, int] = attr.Factory(dict)
    applications: list[models.Application] = attr.Factory(list)
    failure: str | None = None
    llm_limit_reached: bool = False
    llm_stopped: bool = False
    daily_cap_reached: bool = False

    @property
    def new_company_count(self) -> int:
        return sum(self.new_companies_by_source.values())

    @property
    def scored_company_count(self) -> int:
        return len({submit_command.normalize_company(name=item.company) for item in self.scored})

    @property
    def prepared_company_count(self) -> int:
        return len({submit_command.normalize_company(name=item.company) for item in self.prepared})

    @property
    def applied_company_count(self) -> int:
        """Count the companies with a filled or sent form in this run."""
        return len(
            {
                submit_command.normalize_company(name=application.company)
                for application in self.applications
                if application.status in APPLIED_STATUSES
            }
        )


LLM_LIMIT_MARKER = 'limit'
# Five calls of the main model at most; the companies after these wait for the next run
MAX_COMPANIES_ASKED_BEFORE_SCORING = 5 * company_size.BATCH_SIZE


def is_llm_limit_error(error: Exception) -> bool:
    return LLM_LIMIT_MARKER in str(error).lower()


KILOBYTES_IN_MEGABYTE = 1024  # ru_maxrss is in kilobytes on Linux


def log_phase_done(phase: str) -> None:
    """Log the peak memory so far, to see which phase grows it."""
    if resource is None:
        log.info("phase done phase=%s", phase)
        return
    peak_rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // KILOBYTES_IN_MEGABYTE
    log.info("phase done phase=%s peak_rss_mb=%s", phase, peak_rss_mb)


def collect_board(
    board: models.KnownBoard, profile: models.Profile, job_store: store.JobStore, client: httpx.Client
) -> int:
    """Collect one board, print how many jobs are new and return that number."""
    jobs = collectors.collect(board=board, client=client, profile=profile, is_known=lambda key: job_store.has_job(key=key))
    new_count = job_store.add(jobs=jobs)
    print(f"{board.company}: {len(jobs)} jobs, {new_count} new")
    return new_count


def save_profile_boards(profile: models.Profile, job_store: store.JobStore) -> None:
    """Add the target companies that have a supported board to the known boards."""
    for company in profile.target_companies:
        source = company.source
        if source is not None and source.ats is not None and source.slug is not None:
            job_store.add_board(
                source=source.ats, slug=source.slug, company=company.name, origin=models.BoardOrigin.PROFILE
            )


def collect_all(profile: models.Profile, job_store: store.JobStore, client: httpx.Client) -> int:
    """Collect every known board and return the new jobs; a failing board must not stop the rest."""
    new_count = 0
    for board in job_store.boards():
        try:
            new_count += collect_board(board=board, profile=profile, job_store=job_store, client=client)
        except Exception as error:  # noqa: BLE001 - one broken board must not stop the run
            log.warning("collect failed company=%s error=%s", board.company, safe_log.describe_error(error=error))
    return new_count


def collect_leads(
    profile: models.Profile, job_store: store.JobStore, client: httpx.Client, sleep: collections.abc.Callable[[float], None]
) -> int:
    """Store the jobs of the aggregators and return the new ones; a failing aggregator must not stop the rest."""
    collect_functions = {
        'arbeitnow': lambda: job_store.add_leads(jobs=collectors.arbeitnow.collect(client=client, sleep=sleep)),
        'adzuna': lambda: job_store.add_leads(jobs=collectors.adzuna.collect(profile=profile, client=client)),
        'jobspy': lambda: job_store.add_leads(jobs=collectors.job_spy.collect(profile=profile, sleep=sleep)),
        # A Workable result is a full job with its form link, so it needs no lookup of the employer
        'workable': lambda: job_store.add(
            jobs=collectors.workable.collect(
                profile=profile, client=client, sleep=sleep, is_known=lambda key: job_store.has_job(key=key)
            )
        ),
    }
    new_count = 0
    for name, collect_function in collect_functions.items():
        try:
            new_count += collect_function()
        except Exception as error:  # noqa: BLE001 - one broken aggregator must not stop the run
            log.warning("collect failed aggregator=%s error=%s", name, safe_log.describe_error(error=error))
    return new_count


def cooldown_companies(job_store: store.JobStore) -> set[str]:
    """Return the companies that must not get a new application now; the mode decides which attempts count."""
    return submit_command.companies_in_cooldown(
        applications=job_store.applications(),
        now=datetime.datetime.now(tz=datetime.timezone.utc),
        statuses=submit_command.cooldown_statuses(mode=settings.SUBMIT_MODE),
    )


def spread_over_companies(jobs: list[models.Job]) -> list[models.Job]:
    """Order jobs one company after another in turns; inside a company the later job in the list comes first."""
    jobs_by_company: dict[str, list[models.Job]] = {}
    for job in reversed(jobs):
        jobs_by_company.setdefault(submit_command.normalize_company(name=job.company), []).append(job)
    turns = itertools.zip_longest(*jobs_by_company.values())
    return [job for turn in turns for job in turn if job is not None]


def form_rank(job: models.Job) -> int:
    """Forms the server sends first, then captcha forms for the person, then jobs without a known form."""
    if job.source in settings.AUTO_SUBMIT_SOURCES:
        return SERVER_SENDS_FORM_RANK
    if job.source in ats_forms.CAPTCHA_SOURCES:
        return PERSON_SENDS_FORM_RANK
    return NO_KNOWN_FORM_RANK


def scoring_rank(job: models.Job, profile: models.Profile) -> tuple[bool, bool, int]:
    """Score jobs with a known form first: those in a priority location, then the others, each by form rank."""
    rank = form_rank(job=job)
    return rank == NO_KNOWN_FORM_RANK, not job_filter.is_priority_location(job=job, profile=profile), rank


def best_job_per_company(jobs: list[models.Job], cooled_companies: set[str]) -> list[models.Job]:
    """Keep the first job of each company, skipping the companies in cooldown; the jobs are best first."""
    best_jobs: dict[str, models.Job] = {}
    for job in jobs:
        company = submit_command.normalize_company(name=job.company)
        if company not in cooled_companies:
            best_jobs.setdefault(company, job)
    return list(best_jobs.values())


def reject_by_rules(
    jobs: list[models.Job], profile: models.Profile, job_store: store.JobStore
) -> tuple[list[models.Job], int]:
    """Mark jobs that fail the rules as rejected; return the others and the rejected count."""
    kept_jobs = []
    rejected_count = 0
    for job in jobs:
        result = job_filter.check(job=job, profile=profile)
        if result.passed:
            kept_jobs.append(job)
        else:
            job_store.mark_rejected(job=job, reason=result.reason)
            rejected_count += 1
    return kept_jobs, rejected_count


def score_jobs(
    jobs: list[models.Job],
    profile: models.Profile,
    cv_text: str,
    job_store: store.JobStore,
    llm_client: llm.Llm,
    summary: RunSummary,
    deadline: run_deadline.RunDeadline,
) -> int:
    """Score at most the per-run limit of jobs; a failed job stays pending. Return the failures in a row."""
    failures_in_row = 0
    for job in jobs[: settings.MAX_SCORES_PER_RUN]:
        if deadline.expired():
            log.warning("run deadline reached, the other jobs wait for the next run")
            break
        try:
            result = scorer.score(job=job, profile=profile, cv_text=cv_text, llm=llm_client)
        except llm.LlmError as error:
            log.warning("scoring failed job=%s error=%s", job.key, error)
            failures_in_row += 1
            summary.llm_limit_reached = summary.llm_limit_reached or is_llm_limit_error(error=error)
            if failures_in_row >= settings.MAX_LLM_FAILURES_IN_ROW:
                log.warning("stop scoring after %s failures in a row", failures_in_row)
                summary.llm_stopped = True
                return failures_in_row
            continue
        failures_in_row = 0
        rejection_reason = scorer.rejection_reason(result=result, job=job, profile=profile)
        if rejection_reason is not None:
            job_store.mark_rejected(job=job, reason=rejection_reason)
            summary.rejected_count += 1
            summary.rejected_after_scoring.append(f'{job.title}: {rejection_reason}')
            continue
        job_store.mark_scored(job=job, score=result.score, reason=result.reason)
        summary.scored.append(ScoredJob(score=result.score, company=job.company, title=job.title))
    return failures_in_row


def waiting_jobs(job_store: store.JobStore) -> list[models.Job]:
    """Return the jobs that wait for preparation or for the person."""
    return [
        *job_store.ready_to_prepare(min_score=settings.SCORE_THRESHOLD),
        *job_store.with_status(statuses=[models.JobStatus.PREPARED, models.JobStatus.FILLED, models.JobStatus.MANUAL]),
    ]


def save_company_sizes(
    min_employees: int,
    jobs: list[models.Job],
    job_store: store.JobStore,
    llm_client: llm.Llm,
    summary: RunSummary,
    deadline: run_deadline.RunDeadline,
) -> None:
    """Ask for the size of the companies of the jobs in batches and store each answer at once."""
    for start in range(0, len(jobs), company_size.BATCH_SIZE):
        if deadline.expired():
            log.warning("run deadline reached, the other companies wait for the next run")
            return
        try:
            sizes = company_size.estimate(
                jobs=jobs[start : start + company_size.BATCH_SIZE], min_employees=min_employees, llm_client=llm_client
            )
        except llm.LlmError as error:
            log.warning("company size check failed error=%s", error)
            summary.llm_limit_reached = summary.llm_limit_reached or is_llm_limit_error(error=error)
            return
        for company, size in sizes.items():
            job_store.save_company_size(company=company, size=size)


def first_job_of_unknown_companies(jobs: list[models.Job], job_store: store.JobStore) -> list[models.Job]:
    """Return one job of each company without a stored size, in the order of the jobs."""
    known_sizes = job_store.company_sizes()
    first_job_of_company: dict[str, models.Job] = {}
    for job in jobs:
        company = submit_command.normalize_company(name=job.company)
        if company not in known_sizes:
            first_job_of_company.setdefault(company, job)
    return list(first_job_of_company.values())


def keep_jobs_of_big_companies(
    jobs: list[models.Job],
    profile: models.Profile,
    job_store: store.JobStore,
    llm_client: llm.Llm,
    summary: RunSummary,
    deadline: run_deadline.RunDeadline,
) -> list[models.Job]:
    """Before scoring, ask the size of the next companies in line; reject the jobs of small ones, keep the others.

    A company without an answer is neither scored nor rejected, so it waits for the next run.
    """
    min_employees = profile.min_company_employees
    if min_employees is None:
        return jobs
    save_company_sizes(
        min_employees=min_employees,
        jobs=first_job_of_unknown_companies(jobs=jobs, job_store=job_store)[:MAX_COMPANIES_ASKED_BEFORE_SCORING],
        job_store=job_store,
        llm_client=llm_client,
        summary=summary,
        deadline=deadline,
    )
    sizes = job_store.company_sizes()
    kept_jobs = []
    for job in jobs:
        size = sizes.get(submit_command.normalize_company(name=job.company))
        if size is None:
            continue
        reason = company_size.too_small_reason(size=size, min_employees=min_employees)
        if reason is None:
            kept_jobs.append(job)
        else:
            job_store.mark_rejected(job=job, reason=reason)
            summary.rejected_count += 1
    return kept_jobs


def check_company_sizes(
    profile: models.Profile,
    job_store: store.JobStore,
    llm_client: llm.Llm,
    summary: RunSummary,
    deadline: run_deadline.RunDeadline,
) -> None:
    """Reject the waiting jobs of companies that are too small or of unknown size; ask the size once per company."""
    min_employees = profile.min_company_employees
    if min_employees is None:
        return
    jobs = waiting_jobs(job_store=job_store)
    save_company_sizes(
        min_employees=min_employees,
        jobs=first_job_of_unknown_companies(jobs=jobs, job_store=job_store),
        job_store=job_store,
        llm_client=llm_client,
        summary=summary,
        deadline=deadline,
    )
    sizes = job_store.company_sizes()
    for job in jobs:
        size = sizes.get(submit_command.normalize_company(name=job.company))
        if size is None:
            continue
        reason = company_size.too_small_reason(size=size, min_employees=min_employees)
        if reason is not None:
            job_store.mark_rejected(job=job, reason=reason)
            summary.rejected_count += 1
            summary.rejected_after_scoring.append(f'{job.company} / {job.title}: {reason}')


def prepare_job(
    job: models.Job,
    cv_text: str,
    answers_text: str,
    job_store: store.JobStore,
    llm_client: llm.Llm,
    cv_renderer: pdf.CvRenderer,
    letter_renderer: pdf.CvRenderer,
    summary: RunSummary,
    deadline: run_deadline.RunDeadline,
) -> None:
    """Tailor one job; files are written even when a fact check fails, so the person can look.

    A failed fact check gets one more attempt that is told the problems. A deadline stops the retry and the job
    stays scored.
    """
    tailored = tailor.tailor(job=job, cv_text=cv_text, answers_text=answers_text, llm=llm_client)
    problems = fact_check.find_problems(
        source_cv=cv_text, answers_text=answers_text, tailored=tailored, job=job, llm=llm_client
    )
    if problems:
        if deadline.expired():
            log.warning("run deadline reached, the job waits for the next run job=%s", job.key)
            return
        log.info("fact check failed, tailoring once more job=%s problems=%s", job.key, problems)
        tailored = tailor.tailor(
            job=job, cv_text=cv_text, answers_text=answers_text, llm=llm_client, problems=problems
        )
        problems = fact_check.find_problems(
            source_cv=cv_text, answers_text=answers_text, tailored=tailored, job=job, llm=llm_client
        )
    files_dir = applications.write_files(
        job=job, tailored=tailored, cv_renderer=cv_renderer, letter_renderer=letter_renderer
    )
    if problems:
        reason = fact_check.failure_reason(problems=problems)
        job_store.mark_manual(job=job, reason=reason)
        summary.manual.append(
            ManualJob(company=job.company, title=job.title, reason=reason, apply_url=job.apply_url, job_key=job.key)
        )
        return
    job_store.mark_prepared(job=job, files_dir=files_dir)
    summary.prepared.append(
        PreparedJob(score=job.score, company=job.company, title=job.title, files_dir=files_dir)
    )


def mark_unsupported(jobs: list[models.Job], job_store: store.JobStore, summary: RunSummary) -> list[models.Job]:
    """Send jobs without a known form to the person with no LLM work; return the jobs that have a form."""
    supported_jobs = []
    for job in jobs:
        job_store.attach_known_board(job=job)
        if ats_forms.form_url(job=job) is not None:
            supported_jobs.append(job)
            continue
        job_store.mark_manual(job=job, reason=submit_command.NOT_A_FORM_REASON)
        summary.unsupported.append(
            ManualJob(
                company=job.company, title=job.title, reason=submit_command.NOT_A_FORM_REASON, apply_url=job.apply_url
            )
        )
    return supported_jobs


def ready_form_jobs(job_store: store.JobStore, summary: RunSummary, profile: models.Profile) -> list[models.Job]:
    """Return the scored jobs above the threshold that have a known form and no application of their vacancy.

    Jobs in a priority location come first; inside each group the best score is first.
    """
    recorded_applications = job_store.applications()
    new_vacancies = [
        job
        for job in job_store.ready_to_prepare(min_score=settings.SCORE_THRESHOLD)
        if not submit_command.vacancy_already_applied(job=job, applications=recorded_applications)
    ]
    checked_vacancies = submit_command.jobs_of_checked_companies(jobs=new_vacancies, job_store=job_store, profile=profile)
    form_jobs = mark_unsupported(jobs=checked_vacancies, job_store=job_store, summary=summary)
    return sorted(form_jobs, key=lambda job: not job_filter.is_priority_location(job=job, profile=profile))


def manual_job_of(application: models.Application, signed_link: str | None = None) -> ManualJob:
    return ManualJob(
        company=application.company,
        title=application.title,
        reason=submit_command.manual_reason(application=application),
        apply_url=application.apply_url,
        signed_link=signed_link,
        job_key=application.job_key,
    )


def signed_link_of_prepared_job(job_key: str) -> str | None:
    """Return the signed link of a job with its plan, fields and CV saved, or None when the phone flow is off or one is missing."""
    return phone_link.link_for(job_key=job_key) if autofill.has_autofill_data(job_key=job_key) else None


def prepare_and_hand_over(
    job: models.Job,
    submitter: submit_command.Submitter,
    cv_text: str,
    answers_text: str,
    job_store: store.JobStore,
    llm_client: llm.Llm,
    cv_renderer: pdf.CvRenderer,
    letter_renderer: pdf.CvRenderer,
    summary: RunSummary,
    deadline: run_deadline.RunDeadline,
) -> None:
    """Prepare a captcha job, plan its form with no click, and hand it over with its signed link.

    A job that is not prepared or whose form cannot be planned is not handed over.
    """
    prepared_before = len(summary.prepared)
    prepare_job(
        job=job,
        cv_text=cv_text,
        answers_text=answers_text,
        job_store=job_store,
        llm_client=llm_client,
        cv_renderer=cv_renderer,
        letter_renderer=letter_renderer,
        summary=summary,
        deadline=deadline,
    )
    if len(summary.prepared) == prepared_before:
        return
    plan_failure = submitter.plan_for_phone(job=job)
    if plan_failure is not None:
        summary.manual.append(manual_job_of(application=plan_failure))
        return
    application = submit_command.hand_over_job(job=job, job_store=job_store, mode=settings.SUBMIT_MODE)
    if application is not None:
        summary.hand_overs.append(
            manual_job_of(application=application, signed_link=phone_link.link_for(job_key=job.key))
        )


def hand_over_captcha_jobs(
    profile: models.Profile,
    cv_text: str,
    answers_text: str,
    form_answers_text: str,
    job_store: store.JobStore,
    llm_client: llm.Llm,
    cv_renderer: pdf.CvRenderer,
    letter_renderer: pdf.CvRenderer,
    form_opener: form_browser.FormOpener,
    summary: RunSummary,
    failures_in_row: int,
    deadline: run_deadline.RunDeadline,
) -> int:
    """Give the jobs of captcha forms to the person: best score first, one per company, up to the cap.

    With the phone flow on, each job is prepared and its form is planned first, and the cap counts the jobs tried.
    With it off, no LLM work is done. Return the LLM failures in a row.
    """
    if settings.SUBMIT_MODE == models.SubmitMode.OFF:
        return failures_in_row
    submitter = submit_command.Submitter(
        profile=profile,
        cv_text=cv_text,
        answers_text=answers_text,
        form_answers_text=form_answers_text,
        job_store=job_store,
        llm_client=llm_client,
        opener=form_opener,
        mode=settings.SUBMIT_MODE,
        deadline=deadline,
    )
    tried_count = 0
    handled_companies: set[str] = set()
    for job in ready_form_jobs(job_store=job_store, summary=summary, profile=profile):
        if tried_count >= settings.MAX_HAND_OVERS_PER_RUN:
            log.info("hand-over cap reached, the other jobs wait for the next run")
            break
        company = submit_command.normalize_company(name=job.company)
        if not submit_command.is_assist_source(source=job.source) or company in handled_companies:
            continue
        if job.source not in ats_forms.CAPTCHA_SOURCES:
            continue
        if not phone_link.is_enabled():
            application = submit_command.hand_over_job(job=job, job_store=job_store, mode=settings.SUBMIT_MODE)
            if application is not None:
                tried_count += 1
                handled_companies.add(company)
                summary.hand_overs.append(manual_job_of(application=application))
            continue
        if submit_command.hand_over_is_blocked(job=job, job_store=job_store, mode=settings.SUBMIT_MODE):
            continue
        if deadline.expired():
            log.warning("run deadline reached, the other jobs wait for the next run")
            break
        if failures_in_row >= settings.MAX_LLM_FAILURES_IN_ROW:
            log.warning("stop preparing after %s failures in a row", failures_in_row)
            summary.llm_stopped = True
            break
        tried_count += 1
        handled_companies.add(company)
        try:
            prepare_and_hand_over(
                job=job,
                submitter=submitter,
                cv_text=cv_text,
                answers_text=answers_text,
                job_store=job_store,
                llm_client=llm_client,
                cv_renderer=cv_renderer,
                letter_renderer=letter_renderer,
                summary=summary,
                deadline=deadline,
            )
        except (llm.LlmError, pdf.RenderError) as error:
            log.warning("preparing failed job=%s error=%s", job.key, error)
            failures_in_row += 1
            summary.llm_limit_reached = summary.llm_limit_reached or is_llm_limit_error(error=error)
            summary.llm_stopped = summary.llm_stopped or failures_in_row >= settings.MAX_LLM_FAILURES_IN_ROW
        else:
            failures_in_row = 0
    return failures_in_row


def prepare_jobs(
    profile: models.Profile,
    cv_text: str,
    answers_text: str,
    job_store: store.JobStore,
    llm_client: llm.Llm,
    cv_renderer: pdf.CvRenderer,
    letter_renderer: pdf.CvRenderer,
    summary: RunSummary,
    failures_in_row: int,
    deadline: run_deadline.RunDeadline,
) -> int:
    """Prepare the best scored jobs the server can send; a failed job stays scored. Return the LLM failures in a row."""
    server_jobs = [
        job
        for job in ready_form_jobs(job_store=job_store, summary=summary, profile=profile)
        if not submit_command.is_assist_source(source=job.source)
    ]
    jobs = best_job_per_company(jobs=server_jobs, cooled_companies=cooldown_companies(job_store=job_store))[
        : settings.MAX_PREPARES_PER_RUN
    ]
    for job in jobs:
        if deadline.expired():
            log.warning("run deadline reached, the other jobs wait for the next run")
            break
        if failures_in_row >= settings.MAX_LLM_FAILURES_IN_ROW:
            log.warning("stop preparing after %s failures in a row", failures_in_row)
            summary.llm_stopped = True
            break
        try:
            prepare_job(
                job=job,
                cv_text=cv_text,
                answers_text=answers_text,
                job_store=job_store,
                llm_client=llm_client,
                cv_renderer=cv_renderer,
                letter_renderer=letter_renderer,
                summary=summary,
                deadline=deadline,
            )
        except (llm.LlmError, pdf.RenderError) as error:
            log.warning("preparing failed job=%s error=%s", job.key, error)
            failures_in_row += 1
            summary.llm_limit_reached = summary.llm_limit_reached or is_llm_limit_error(error=error)
            summary.llm_stopped = summary.llm_stopped or failures_in_row >= settings.MAX_LLM_FAILURES_IN_ROW
        else:
            failures_in_row = 0
    return failures_in_row


def submit_jobs(
    profile: models.Profile,
    cv_text: str,
    answers_text: str,
    form_answers_text: str,
    job_store: store.JobStore,
    llm_client: llm.Llm,
    form_opener: form_browser.FormOpener,
    summary: RunSummary,
    deadline: run_deadline.RunDeadline,
    code_source: email_code.CodeSource | None = None,
) -> None:
    """Fill the forms of prepared jobs; what waits for the person joins the manual queue."""
    submitter = submit_command.Submitter(
        profile=profile,
        cv_text=cv_text,
        answers_text=answers_text,
        form_answers_text=form_answers_text,
        job_store=job_store,
        llm_client=llm_client,
        opener=form_opener,
        mode=settings.SUBMIT_MODE,
        deadline=deadline,
        code_source=code_source,
    )
    summary.applications = submitter.run()
    summary.daily_cap_reached = settings.SUBMIT_MODE == models.SubmitMode.AUTO and submit_command.daily_cap_reached(
        sent_applications=job_store.applications(), now=datetime.datetime.now(tz=datetime.timezone.utc)
    )
    for application in summary.applications:
        if submit_command.is_hand_over(application=application):
            summary.hand_overs.append(
                manual_job_of(application=application, signed_link=signed_link_of_prepared_job(job_key=application.job_key))
            )
        elif application.status in WAITING_STATUSES:
            summary.manual.append(manual_job_of(application=application))


VACUUM_MIN_FREE_SHARE = 0.2


def clean_up(job_store: store.JobStore) -> None:
    """Remove old job files and the text of old rejected jobs, so the small disk does not fill up.

    A prepared job that lost its files goes back to scored, so it is prepared again when it is still wanted.
    """
    now = datetime.datetime.now(tz=datetime.timezone.utc)
    applications.delete_old_files(older_than=now - datetime.timedelta(days=settings.FILES_RETENTION_DAYS))
    for job in job_store.with_status(statuses=[models.JobStatus.PREPARED, models.JobStatus.FILLED]):
        if not applications.files_dir(job_key=job.key).is_dir():
            log.info("prepared job lost its files, it will be prepared again job=%s", job.key)
            job_store.set_job_state(job_key=job.key, status=models.JobStatus.SCORED, reason=None)
    job_store.clear_old_rejected_descriptions(
        older_than=now - datetime.timedelta(days=settings.REJECTED_DESCRIPTION_RETENTION_DAYS)
    )
    job_store.vacuum_if_sparse(min_free_share=VACUUM_MIN_FREE_SHARE)


def print_summary(summary: RunSummary) -> None:
    print(
        f"New leads: {summary.new_lead_count}, resolved to boards: {summary.resolved.resolved_to_boards}, "
        f"kept as jobs: {summary.resolved.kept_as_jobs}"
    )
    for board_name in summary.resolved.new_boards:
        print(f"  new board: {board_name}")
    print(
        f"New jobs: {summary.new_count}, rejected: {summary.rejected_count}, "
        f"scored: {len(summary.scored)} ({summary.scored_company_count} companies), still pending: {summary.pending_count}"
    )
    print(
        f"Companies: scored {summary.scored_company_count}, prepared {summary.prepared_company_count}, "
        f"filled or sent {summary.applied_company_count}"
    )
    for scored_job in sorted(summary.scored, key=lambda item: item.score, reverse=True):
        print(f"  {scored_job.score} {scored_job.title}")
    for line in summary.rejected_after_scoring:
        print(f"  rejected after scoring: {line}")
    for prepared_job in summary.prepared:
        print(
            f"  prepared: {prepared_job.score} {prepared_job.company} / {prepared_job.title}: "
            f"{prepared_job.files_dir}"
        )
    for application in summary.applications:
        if application.status in (models.ApplicationStatus.FILLED, models.ApplicationStatus.SENT):
            print(f"  {application.status}: {application.company} / {application.title}: {application.screenshot_path}")
    for hand_over in summary.hand_overs:
        print(f"  hand over: {hand_over.company} / {hand_over.title}")
    for manual_job in summary.manual:
        print(f"  manual: {manual_job.company} / {manual_job.title}: {manual_job.reason}")
    for unsupported_job in summary.unsupported:
        print(f"  not supported: {unsupported_job.company} / {unsupported_job.title}: {unsupported_job.apply_url}")


def run(
    profile: models.Profile,
    cv_text: str,
    answers_text: str,
    form_answers_text: str,
    job_store: store.JobStore,
    client: httpx.Client,
    llm_client: llm.Llm,
    score_llm_client: llm.Llm,
    cv_renderer: pdf.CvRenderer,
    letter_renderer: pdf.CvRenderer,
    form_opener: form_browser.FormOpener,
    sleep: collections.abc.Callable[[float], None],
    summary: RunSummary,
    deadline: run_deadline.RunDeadline,
    code_source: email_code.CodeSource | None = None,
) -> None:
    """Collect jobs, reject by rules, score what is left, prepare the best matches, then fill their forms.

    The summary is filled as the run goes, so a caller still has the part that was done if the run fails.
    """
    started_at = datetime.datetime.now(tz=datetime.timezone.utc)
    clean_up(job_store=job_store)
    save_profile_boards(profile=profile, job_store=job_store)
    summary.new_lead_count = collect_leads(profile=profile, job_store=job_store, client=client, sleep=sleep)
    log_phase_done(phase='collect_leads')
    summary.resolved = leads.resolve_pending(
        profile=profile, job_store=job_store, client=client, sleep=sleep, limit=settings.MAX_RESOLVES_PER_RUN
    )
    log_phase_done(phase='resolve_leads')
    summary.new_companies_by_source = job_store.count_new_boards_by_source(since=started_at - NEW_COMPANIES_WINDOW)
    summary.new_count = summary.resolved.kept_as_jobs + collect_all(
        profile=profile, job_store=job_store, client=client
    )
    log_phase_done(phase='collect_boards')
    summary.new_by_source = job_store.count_new_by_source(since=started_at)
    kept_jobs, summary.rejected_count = reject_by_rules(
        jobs=job_store.pending(), profile=profile, job_store=job_store
    )
    cooled_companies = cooldown_companies(job_store=job_store)
    kept_jobs = spread_over_companies(
        jobs=[
            job for job in kept_jobs if submit_command.normalize_company(name=job.company) not in cooled_companies
        ]
    )
    # A stable sort keeps the turns over companies inside each rank
    kept_jobs = sorted(kept_jobs, key=lambda job: scoring_rank(job=job, profile=profile))
    kept_jobs = keep_jobs_of_big_companies(
        jobs=kept_jobs, profile=profile, job_store=job_store, llm_client=llm_client, summary=summary, deadline=deadline
    )
    log_phase_done(phase='company_size_before_scoring')
    failures_in_row = score_jobs(
        jobs=kept_jobs,
        profile=profile,
        cv_text=cv_text,
        job_store=job_store,
        llm_client=score_llm_client,
        summary=summary,
        deadline=deadline,
    )
    log_phase_done(phase='score')
    check_company_sizes(
        profile=profile, job_store=job_store, llm_client=llm_client, summary=summary, deadline=deadline
    )
    log_phase_done(phase='company_size')
    # Forms the server sends go first, so the LLM limit or the deadline cuts the hand-overs, not the sends
    failures_in_row = prepare_jobs(
        profile=profile,
        cv_text=cv_text,
        answers_text=answers_text,
        job_store=job_store,
        llm_client=llm_client,
        cv_renderer=cv_renderer,
        letter_renderer=letter_renderer,
        summary=summary,
        failures_in_row=failures_in_row,
        deadline=deadline,
    )
    log_phase_done(phase='prepare')
    submit_jobs(
        profile=profile,
        cv_text=cv_text,
        answers_text=answers_text,
        form_answers_text=form_answers_text,
        job_store=job_store,
        llm_client=llm_client,
        form_opener=form_opener,
        summary=summary,
        deadline=deadline,
        code_source=code_source,
    )
    log_phase_done(phase='submit')
    hand_over_captcha_jobs(
        profile=profile,
        cv_text=cv_text,
        answers_text=answers_text,
        form_answers_text=form_answers_text,
        job_store=job_store,
        llm_client=llm_client,
        cv_renderer=cv_renderer,
        letter_renderer=letter_renderer,
        form_opener=form_opener,
        summary=summary,
        failures_in_row=failures_in_row,
        deadline=deadline,
    )
    log_phase_done(phase='hand_over')
    summary.pending_count = len(job_store.pending())
    print_summary(summary=summary)
