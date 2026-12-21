import collections.abc
import datetime
import logging
import pathlib
import urllib.parse

import attr

from . import (
    applications,
    ats_forms,
    email_code,
    fact_check,
    form_browser,
    form_mapper,
    job_filter,
    llm,
    models,
    run_deadline,
    settings,
    stats,
    store,
)

log = logging.getLogger(__name__)

NOT_A_FORM_REASON = "apply on the site"
NO_FORM_LINK_REASON = "apply on the site: the apply link has no known form"
NOT_AN_ATS_FORM_REASON = "apply on the site: the page is not an application form"
CAPTCHA_REASON = "captcha"
JOB_CLOSED_REASON = "the job is closed"
SKIPPED_REASON = "removed by the person"
UNKNOWN_QUESTION_REASON_PREFIX = "unknown question: "
FORM_NEEDS_CORRECTIONS_REASON = "the form needs corrections"
SUBMIT_STARTED_REASON = "submit started, no result recorded"
NO_CONFIRMATION_REASON = "no confirmation after submit"
EMAIL_CODE_NEEDED_REASON = "e-mail code needed"
ASSIST_SOLVE_CAPTCHA_MESSAGE = "Solve the captcha or type the e-mail code in the browser window, then wait for the confirmation..."
ASSIST_NOT_CONFIRMED_REASON = "no confirmation in the browser window"
FORM_SCREENSHOT_NAME = 'form.png'
SUBMITTED_SCREENSHOT_NAME = 'submitted.png'
FAILED_REASON_PREFIX = "failed: "
# An unconfirmed submit may have been sent, so it counts for the limits like a sent one
LIMIT_STATUSES = (models.ApplicationStatus.SENT, models.ApplicationStatus.UNCONFIRMED)
VACANCY_STATUSES = (*LIMIT_STATUSES, models.ApplicationStatus.FILLED)
# A form uses a slot of the per-run cap only if it was sent, may have been sent, or was filled in dry run
RUN_CAP_STATUSES = (*LIMIT_STATUSES, models.ApplicationStatus.FILLED)


def daily_cap_reached(sent_applications: list[models.Application], now: datetime.datetime) -> bool:
    """Check whether today's sent applications reached the daily cap."""
    return stats.sent_today_count(applications=sent_applications, now=now, statuses=LIMIT_STATUSES) >= settings.MAX_APPLICATIONS_PER_DAY


def normalize_apply_url(url: str) -> str:
    """Return the link without scheme, query, fragment and trailing slash, with the host in lower case."""
    parts = urllib.parse.urlsplit(url.strip())
    return f"{(parts.hostname or '').lower()}{parts.path.rstrip('/')}"


def vacancy_already_applied(job: models.Job, applications: list[models.Application]) -> bool:
    """Check whether another job with the same apply link already got a filled, sent or unconfirmed application."""
    apply_url = normalize_apply_url(url=job.apply_url)
    return any(
        application.status in VACANCY_STATUSES
        and application.job_key != job.key
        and normalize_apply_url(url=application.apply_url) == apply_url
        for application in applications
    )


def normalize_company(name: str) -> str:
    """Return the company name in the form used to compare companies."""
    return name.strip().lower()


def jobs_of_checked_companies(
    jobs: list[models.Job], job_store: store.JobStore, profile: models.Profile
) -> list[models.Job]:
    """With a minimum company size, keep only the jobs whose company has a stored size at or above it."""
    if profile.min_company_employees is None:
        return jobs
    company_sizes = job_store.company_sizes()
    big_enough_companies = {
        company
        for company, size in company_sizes.items()
        if size.employees is not None and size.employees >= profile.min_company_employees
    }
    return [job for job in jobs if normalize_company(name=job.company) in big_enough_companies]


def cooldown_statuses(mode: models.SubmitMode) -> tuple[models.ApplicationStatus, ...]:
    """Statuses that put a company in cooldown; a dry run also counts its own filled forms, to spread over companies."""
    if mode == models.SubmitMode.DRY_RUN:
        return (*LIMIT_STATUSES, models.ApplicationStatus.FILLED)
    return LIMIT_STATUSES


def is_hand_over(application: models.Application) -> bool:
    """Tell whether the server handed the job to the person, who is expected to send it."""
    return application.status == models.ApplicationStatus.MANUAL and application.reason == CAPTCHA_REASON


def companies_in_cooldown(
    applications: list[models.Application], now: datetime.datetime, statuses: tuple[models.ApplicationStatus, ...]
) -> set[str]:
    """Return the normalized names of the companies with an application of the statuses or a hand-over within the cooldown."""
    cooldown_start = now - datetime.timedelta(days=settings.COMPANY_COOLDOWN_DAYS)
    return {
        normalize_company(name=application.company)
        for application in applications
        if (application.status in statuses or is_hand_over(application=application))
        and application.attempted_at > cooldown_start
    }


def is_assist_source(source: models.SourceKind) -> bool:
    """Tell whether the server leaves the form of this source to the person, because it shows a captcha."""
    return source in ats_forms.FORM_SOURCES and source not in settings.AUTO_SUBMIT_SOURCES


def hand_over_is_blocked(job: models.Job, job_store: store.JobStore, mode: models.SubmitMode) -> bool:
    """Tell whether the vacancy already has an application or the company is in cooldown."""
    recorded_applications = job_store.applications()
    if vacancy_already_applied(job=job, applications=recorded_applications):
        log.info("vacancy already has an application, job waits job=%s", job.key)
        return True
    cooled_companies = companies_in_cooldown(
        applications=recorded_applications,
        now=datetime.datetime.now(tz=datetime.timezone.utc),
        statuses=cooldown_statuses(mode=mode),
    )
    if normalize_company(name=job.company) in cooled_companies:
        log.info("company cooldown, job waits job=%s", job.key)
        return True
    return False


def hand_over_job(job: models.Job, job_store: store.JobStore, mode: models.SubmitMode) -> models.Application | None:
    """Give a job of a captcha form to the person, unless its company or vacancy is blocked. No form is opened."""
    if hand_over_is_blocked(job=job, job_store=job_store, mode=mode):
        return None
    application = new_application(
        job=job, mode=mode, status=models.ApplicationStatus.MANUAL, reason=CAPTCHA_REASON
    )
    job_store.save_application(application=application)
    job_store.mark_manual(job=job, reason=CAPTCHA_REASON)
    return application


def new_application(
    job: models.Job,
    mode: models.SubmitMode,
    status: models.ApplicationStatus,
    reason: str | None,
    screenshot_path: pathlib.Path | None = None,
) -> models.Application:
    return models.Application(
        job_key=job.key,
        company=job.company,
        title=job.title,
        source=job.source,
        apply_url=job.apply_url,
        mode=models.ApplicationMode(mode),
        status=status,
        reason=reason,
        screenshot_path=screenshot_path,
        attempted_at=datetime.datetime.now(tz=datetime.timezone.utc),
    )


def record_sent_by_person(job: models.Job, job_store: store.JobStore) -> None:
    """Record that the person sent the form in their own browser, the same way as a sent assisted form."""
    sent = new_application(job=job, mode=models.SubmitMode.AUTO, status=models.ApplicationStatus.SENT, reason=None)
    job_store.save_application(application=sent)
    job_store.mark_sent(job=job)


def record_skipped_by_person(job: models.Job, job_store: store.JobStore) -> None:
    """Record that the person removed the job: the record replaces the hand-over, so the company leaves the cooldown, and the job is never picked again."""
    skipped = new_application(
        job=job, mode=models.SubmitMode.AUTO, status=models.ApplicationStatus.MANUAL, reason=SKIPPED_REASON
    )
    job_store.save_application(application=skipped)
    job_store.mark_rejected(job=job, reason=SKIPPED_REASON)


def has_prepared_files(job: models.Job) -> bool:
    """Tell whether the job has its tailored files; a job handed over before preparing has none."""
    return (applications.files_dir(job_key=job.key) / applications.COVER_LETTER_NAME).is_file()


def assist_jobs(job_store: store.JobStore) -> list[models.Job]:
    """Return the jobs for assisted apply: prepared jobs of non-auto sources and form jobs stopped by a captcha.

    A captcha job without its files is left out: the person applies to it from the link in the report.
    """
    prepared = [job for job in job_store.with_status(statuses=[models.JobStatus.PREPARED]) if is_assist_source(job.source)]
    captcha = [
        job
        for job in job_store.with_status(statuses=[models.JobStatus.MANUAL])
        if job.source in ats_forms.FORM_SOURCES and job.reason == CAPTCHA_REASON and has_prepared_files(job=job)
    ]
    return prepared + captcha


def manual_reason(application: models.Application) -> str | None:
    """Return the manual-queue reason of an application; a failed form is marked, as it may have been sent."""
    if application.status == models.ApplicationStatus.FAILED:
        return f'{FAILED_REASON_PREFIX}{application.reason}'
    return application.reason


class PlanRejectedError(Exception):
    """The form cannot be planned: a required question has no answer or an answer failed the fact check."""


# Errors that end the attempt on one form; the error decides what happens to the job
NOT_SENT_ERRORS = (form_browser.NotAnAtsFormError, form_browser.JobClosedError, form_browser.FormError, PlanRejectedError)


@attr.s(kw_only=True, auto_attribs=True)
class Submitter:
    """Fill and send the forms of prepared jobs, one browser page at a time."""

    profile: models.Profile
    cv_text: str
    answers_text: str
    form_answers_text: str
    job_store: store.JobStore
    llm_client: llm.Llm
    opener: form_browser.FormOpener
    deadline: run_deadline.RunDeadline
    mode: models.SubmitMode
    job_keys: list[str] = attr.Factory(list)
    max_forms: int | None = None
    code_source: email_code.CodeSource | None = None
    # Assisted: a person solves the captcha in a visible window; the jobs are the ones the server leaves alone
    assisted: bool = False
    announce: collections.abc.Callable[[str], None] = lambda message: None

    def run(self) -> list[models.Application]:
        """Handle the prepared jobs within the limits and return what was recorded."""
        if self.mode == models.SubmitMode.OFF:
            log.info("submitting is off")
            return []
        if self.assisted:
            jobs = assist_jobs(job_store=self.job_store)
        else:
            statuses = [models.JobStatus.PREPARED]
            if self.mode == models.SubmitMode.AUTO:
                statuses.append(models.JobStatus.FILLED)
            jobs = self.job_store.with_status(statuses=statuses)
        if self.job_keys:
            jobs = [job for job in jobs if job.key in self.job_keys]
        jobs = jobs_of_checked_companies(jobs=jobs, job_store=self.job_store, profile=self.profile)
        results: list[models.Application] = []
        form_jobs: list[models.Job] = []
        for job in jobs:
            if is_assist_source(source=job.source) and not self.assisted:
                hand_over = hand_over_job(job=job, job_store=self.job_store, mode=self.mode)
                if hand_over is not None:
                    results.append(hand_over)
            elif job.source in ats_forms.FORM_SOURCES:
                form_jobs.append(job)
            else:
                not_a_form = self._new_application(job=job, reason=NOT_A_FORM_REASON)
                results.append(self._record(job=job, application=not_a_form))
        return results + self._submit_forms(jobs=form_jobs)

    def _submit_forms(self, jobs: list[models.Job]) -> list[models.Application]:
        results: list[models.Application] = []
        sent_or_filled_forms = 0
        max_forms = settings.MAX_SUBMITS_PER_RUN if self.max_forms is None else self.max_forms
        failures_in_row = 0
        attempted_companies: set[str] = set()
        for job in jobs:
            if self.deadline.expired():
                log.warning("run deadline reached, the other jobs wait for the next run")
                break
            if sent_or_filled_forms >= max_forms:
                log.info("submit cap reached, the other jobs wait for the next run")
                break
            now = datetime.datetime.now(tz=datetime.timezone.utc)
            recorded_applications = self.job_store.applications()
            if self.assisted:
                # The person is working on the handed-over jobs now, so they must not block themselves
                cooldown_applications = [item for item in recorded_applications if not is_hand_over(application=item)]
            else:
                cooldown_applications = recorded_applications
            if self.mode == models.SubmitMode.AUTO and daily_cap_reached(
                sent_applications=recorded_applications, now=now
            ):
                log.info("daily cap reached, the other jobs wait for the next day")
                break
            company = normalize_company(name=job.company)
            cooled_companies = companies_in_cooldown(
                applications=cooldown_applications, now=now, statuses=cooldown_statuses(mode=self.mode)
            )
            if vacancy_already_applied(job=job, applications=recorded_applications):
                log.info("vacancy already has an application, job waits job=%s", job.key)
                continue
            if company in cooled_companies or company in attempted_companies:
                log.info("company cooldown or already handled in this run, job waits job=%s", job.key)
                continue
            self.job_store.attach_known_board(job=job)
            form_url = ats_forms.form_url(job=job)
            if form_url is None:
                no_link = self._new_application(job=job, reason=NO_FORM_LINK_REASON)
                results.append(self._record(job=job, application=no_link))
                continue
            attempted_companies.add(company)
            self.announce(f"{job.company} | {job.title}: opening the form")
            try:
                application = self._apply(job=job, form_url=form_url)
            except llm.LlmError as error:
                log.warning("filling failed job=%s error=%s", job.key, error)
                failures_in_row += 1
                if failures_in_row >= settings.MAX_LLM_FAILURES_IN_ROW:
                    log.warning("stop submitting after %s failures in a row", failures_in_row)
                    break
                continue
            failures_in_row = failures_in_row + 1 if application.status == models.ApplicationStatus.FAILED else 0
            results.append(self._record(job=job, application=application))
            if application.status in RUN_CAP_STATUSES:
                sent_or_filled_forms += 1
            if failures_in_row >= settings.MAX_LLM_FAILURES_IN_ROW:
                log.warning("stop submitting after %s failures in a row", failures_in_row)
                break
        return results

    def _new_application(
        self,
        job: models.Job,
        reason: str | None,
        status: models.ApplicationStatus = models.ApplicationStatus.MANUAL,
        screenshot_path: pathlib.Path | None = None,
    ) -> models.Application:
        return new_application(
            job=job, mode=self.mode, status=status, reason=reason, screenshot_path=screenshot_path
        )

    def _record(self, job: models.Job, application: models.Application) -> models.Application:
        self.job_store.save_application(application=application)
        if application.status == models.ApplicationStatus.FILLED:
            self.job_store.mark_filled(job=job)
        elif application.status == models.ApplicationStatus.SENT:
            self.job_store.mark_sent(job=job)
        elif application.status == models.ApplicationStatus.FAILED:
            self._record_form_failure(job=job, application=application)
        else:
            self._mark_not_sent(job=job, application=application)
        return application

    def _mark_not_sent(self, job: models.Job, application: models.Application) -> None:
        """A closed job is rejected, as the person has nothing to do; any other job waits in the manual queue."""
        if application.reason == JOB_CLOSED_REASON:
            self.job_store.mark_rejected(job=job, reason=JOB_CLOSED_REASON)
        else:
            self.job_store.mark_manual(job=job, reason=manual_reason(application=application))

    def _record_form_failure(self, job: models.Job, application: models.Application) -> None:
        """A form that was not sent stays queued; after several failed runs it waits for the person. A captcha waits at once."""
        if application.reason == CAPTCHA_REASON:
            self.job_store.mark_manual(job=job, reason=CAPTCHA_REASON)
            return
        failures = self.job_store.add_submit_failure(job=job)
        if failures >= settings.MAX_SUBMIT_FAILURES_PER_JOB:
            self.job_store.mark_manual(job=job, reason=manual_reason(application=application))

    def _apply(self, job: models.Job, form_url: str) -> models.Application:
        files_dir = applications.files_dir(job_key=job.key)
        try:
            with self.opener.open_form(url=form_url) as session:
                return self._fill_and_send(session=session, job=job, files_dir=files_dir)
        except NOT_SENT_ERRORS as error:
            return self._application_for_error(job=job, error=error)

    def _application_for_error(self, job: models.Job, error: Exception) -> models.Application:
        if isinstance(error, form_browser.NotAnAtsFormError):
            return self._new_application(job=job, reason=NOT_AN_ATS_FORM_REASON)
        if isinstance(error, form_browser.JobClosedError):
            return self._new_application(job=job, reason=JOB_CLOSED_REASON)
        if isinstance(error, PlanRejectedError):
            return self._new_application(job=job, reason=str(error))
        return self._new_application(job=job, status=models.ApplicationStatus.FAILED, reason=str(error))

    def plan_for_phone(self, job: models.Job) -> models.Application | None:
        """Plan the form of a prepared job with no fill and no click, and save the plan.

        Return the recorded application when the form cannot be planned; the job then waits for the person to look.
        """
        files_dir = applications.files_dir(job_key=job.key)
        form_url = ats_forms.form_url(job=job)
        if form_url is None:
            no_link = self._new_application(job=job, reason=NO_FORM_LINK_REASON)
            return self._record_phone_plan_failure(job=job, application=no_link)
        try:
            with self.opener.open_form(url=form_url) as session:
                plan = self._plan_form(session=session, job=job, files_dir=files_dir, use_saved_plan=False)
        except NOT_SENT_ERRORS as error:
            failure = self._application_for_error(job=job, error=error)
            return self._record_phone_plan_failure(job=job, application=failure)
        applications.save_form_plan(job_dir=files_dir, plan=plan)
        return None

    def _record_phone_plan_failure(self, job: models.Job, application: models.Application) -> models.Application:
        self.job_store.save_application(application=application)
        self._mark_not_sent(job=job, application=application)
        return application

    def _plan_form(
        self, session: form_browser.FormSession, job: models.Job, files_dir: pathlib.Path, use_saved_plan: bool
    ) -> form_mapper.FormPlan:
        """Read the form and return its plan: the saved one if it fits the fields, else a new one that passed the checks."""
        session.dismiss_cookie_banner()
        fields = session.read_fields()
        if use_saved_plan:
            saved_plan = applications.load_form_plan(job_dir=files_dir)
            field_ids = {field.field_id for field in fields}
            # The saved plan was checked when it was made
            if saved_plan is not None and all(action.field_id in field_ids for action in saved_plan.actions):
                applications.save_form_answers(job_dir=files_dir, plan=saved_plan, fields=fields)
                return saved_plan
        cover_letter = (files_dir / applications.COVER_LETTER_NAME).read_text(encoding='utf-8')
        context = form_mapper.FormContext(
            job=job,
            location=job_filter.matching_location(job=job, profile=self.profile),
            cv_text=self.cv_text,
            cover_letter=cover_letter,
            form_answers=self.form_answers_text,
            answers_text=self.answers_text,
        )
        plan, problems = self._plan_and_check(fields=fields, context=context, problems=[])
        if problems and not self.deadline.expired():
            log.info("form fact check failed, planning once more job=%s problems=%s", job.key, problems)
            plan, problems = self._plan_and_check(fields=fields, context=context, problems=problems)
        if problems:
            raise PlanRejectedError(fact_check.failure_reason(problems=problems))
        applications.save_form_answers(job_dir=files_dir, plan=plan, fields=fields)
        applications.save_form_fields(job_dir=files_dir, fields=fields)
        return plan

    def _plan_and_check(
        self, fields: list[form_reader.FormField], context: form_mapper.FormContext, problems: list[str]
    ) -> tuple[form_mapper.FormPlan, list[str]]:
        """Plan the form, tell the LLM the earlier problems, and return the plan with the problems found in it."""
        plan = form_mapper.plan_form(fields=fields, context=context, llm=self.llm_client, problems=problems)
        if plan.unanswerable_required:
            raise PlanRejectedError(f"no answer for: {'; '.join(plan.unanswerable_required)}")
        found = form_mapper.find_problems(plan=plan, source_text=context.known_facts)
        if not found:
            found = form_mapper.find_unsupported_answers(
                plan=plan, fields=fields, context=context, llm=self.llm_client
            )
        return plan, found

    def _fill_and_send(
        self, session: form_browser.FormSession, job: models.Job, files_dir: pathlib.Path
    ) -> models.Application:
        plan = self._plan_form(session=session, job=job, files_dir=files_dir, use_saved_plan=True)
        session.fill(
            plan=plan,
            cv_path=files_dir / applications.CV_PDF_NAME,
            cover_letter_path=self._cover_letter_pdf(plan=plan, files_dir=files_dir),
        )
        missing_required = session.missing_required()
        if missing_required:
            return self._new_application(job=job, reason=f"{UNKNOWN_QUESTION_REASON_PREFIX}{'; '.join(missing_required)}")
        if session.has_captcha() and not self.assisted:
            return self._new_application(job=job, reason=CAPTCHA_REASON)
        form_screenshot = files_dir / FORM_SCREENSHOT_NAME
        session.screenshot(path=form_screenshot)
        if self.mode == models.SubmitMode.DRY_RUN:
            return self._new_application(
                job=job, status=models.ApplicationStatus.FILLED, reason=None, screenshot_path=form_screenshot
            )
        return self._send(session=session, job=job, files_dir=files_dir, form_screenshot=form_screenshot)

    def _send(
        self,
        session: form_browser.FormSession,
        job: models.Job,
        files_dir: pathlib.Path,
        form_screenshot: pathlib.Path,
    ) -> models.Application:
        started = self._new_application(
            job=job,
            status=models.ApplicationStatus.UNCONFIRMED,
            reason=SUBMIT_STARTED_REASON,
            screenshot_path=form_screenshot,
        )
        self._record(job=job, application=started)
        try:
            outcome = self._submit_with_email_code(session=session)
        except form_browser.SubmitNotClickedError as error:
            # Nothing was sent, so the job goes back to the queue that the started record left
            self.job_store.mark_reopened(job=job)
            return self._new_application(
                job=job, status=models.ApplicationStatus.FAILED, reason=str(error), screenshot_path=form_screenshot
            )
        except form_browser.FormError as error:
            if self.assisted:
                return self._assist_not_sent(job=job, reason=str(error), screenshot_path=form_screenshot)
            return self._new_application(
                job=job, status=models.ApplicationStatus.UNCONFIRMED, reason=str(error), screenshot_path=form_screenshot
            )
        submitted_screenshot = files_dir / SUBMITTED_SCREENSHOT_NAME
        try:
            session.screenshot(path=submitted_screenshot)
        except form_browser.FormError:
            submitted_screenshot = form_screenshot
        if outcome == form_browser.SubmitOutcome.CAPTCHA:
            return self._new_application(
                job=job,
                status=models.ApplicationStatus.FAILED,
                reason=CAPTCHA_REASON,
                screenshot_path=submitted_screenshot,
            )
        if outcome == form_browser.SubmitOutcome.INVALID:
            # The send was refused, so the job goes back to the queue that the started record left
            self.job_store.mark_reopened(job=job)
            return self._new_application(
                job=job,
                status=models.ApplicationStatus.FAILED,
                reason=FORM_NEEDS_CORRECTIONS_REASON,
                screenshot_path=submitted_screenshot,
            )
        if outcome == form_browser.SubmitOutcome.CODE_NEEDED:
            # The form asked for a code and nothing was sent, so the job goes back to the queue
            self.job_store.mark_reopened(job=job)
            return self._new_application(
                job=job,
                status=models.ApplicationStatus.FAILED,
                reason=EMAIL_CODE_NEEDED_REASON,
                screenshot_path=submitted_screenshot,
            )
        if outcome == form_browser.SubmitOutcome.NO_CONFIRMATION and self.assisted:
            return self._assist_not_sent(job=job, reason=ASSIST_NOT_CONFIRMED_REASON, screenshot_path=submitted_screenshot)
        if outcome == form_browser.SubmitOutcome.NO_CONFIRMATION:
            return self._new_application(
                job=job,
                status=models.ApplicationStatus.UNCONFIRMED,
                reason=NO_CONFIRMATION_REASON,
                screenshot_path=submitted_screenshot,
            )
        return self._new_application(
            job=job, status=models.ApplicationStatus.SENT, reason=None, screenshot_path=submitted_screenshot
        )

    def _assist_not_sent(self, job: models.Job, reason: str, screenshot_path: pathlib.Path) -> models.Application:
        """The window was closed or the wait ended, so the job is counted as not sent and goes back to the queue."""
        self.job_store.mark_reopened(job=job)
        return self._new_application(
            job=job, status=models.ApplicationStatus.FAILED, reason=reason, screenshot_path=screenshot_path
        )

    def _submit_with_email_code(self, session: form_browser.FormSession) -> form_browser.SubmitOutcome:
        """Click submit; if the form asks for an e-mail code, read it from the mailbox, type it and click again.

        A missing code gives the CODE_NEEDED outcome, which sends nothing.
        """
        clicked_at = datetime.datetime.now(tz=datetime.timezone.utc)
        if self.assisted:
            self.announce(ASSIST_SOLVE_CAPTCHA_MESSAGE)
        outcome = session.submit(assisted=self.assisted)
        if outcome != form_browser.SubmitOutcome.CODE_NEEDED or self.code_source is None:
            return outcome
        code = self.code_source.wait_for_code(since=clicked_at)
        if code is None:
            return outcome
        try:
            session.enter_code(code=code)
        except form_browser.FormError as error:
            # Typing failed before any click, so nothing was sent
            raise form_browser.SubmitNotClickedError(str(error)) from error
        return session.submit(assisted=self.assisted)

    def _cover_letter_pdf(self, plan: form_mapper.FormPlan, files_dir: pathlib.Path) -> pathlib.Path | None:
        """Give the letter PDF made in the prepare step, only when the form has a file field for it."""
        has_file_field = any(action.action == form_mapper.FieldAction.UPLOAD_COVER_LETTER for action in plan.actions)
        letter_path = files_dir / applications.COVER_LETTER_PDF_NAME
        return letter_path if has_file_field and letter_path.exists() else None
