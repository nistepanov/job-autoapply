import contextlib
import datetime
import pathlib

import pytest

from job_autoapply import applications, form_browser, form_mapper, form_reader, llm, models, run_command, run_deadline, settings, store, submit_command

FIELDS = [
    form_reader.FormField(field_id='f0', label='First name', kind=form_reader.FieldKind.TEXT, required=True),
    form_reader.FormField(field_id='f1', label='Resume', kind=form_reader.FieldKind.FILE, required=True),
]
FILL_ALL = [
    {'field_id': 'f0', 'action': 'fill', 'value': 'Jane'},
    {'field_id': 'f1', 'action': 'upload_cv', 'value': ''},
]


class FakeFormSession:
    def __init__(
        self,
        fields: list[form_reader.FormField],
        captcha_before: bool,
        outcome: form_browser.SubmitOutcome | list[form_browser.SubmitOutcome],
        missing_required: list[str] = (),
    ):
        self._fields = fields
        self._missing_required = list(missing_required)
        self.cookie_banner_dismissed = False
        self._captcha_before = captcha_before
        self._outcomes = list(outcome) if isinstance(outcome, list) else [outcome]
        self.entered_codes: list[str] = []
        self.enter_code_error: form_browser.FormError | None = None
        self.submit_error: form_browser.FormError | None = None
        self.assisted_submits: list[bool] = []
        self.fill_calls: list[tuple[form_mapper.FormPlan, pathlib.Path, pathlib.Path | None]] = []
        self.screenshots: list[pathlib.Path] = []
        self.submit_count = 0

    def read_fields(self) -> list[form_reader.FormField]:
        return self._fields

    def dismiss_cookie_banner(self) -> None:
        self.cookie_banner_dismissed = True

    def missing_required(self) -> list[str]:
        return self._missing_required

    def fill(self, plan, cv_path, cover_letter_path) -> None:
        self.fill_calls.append((plan, cv_path, cover_letter_path))

    def has_captcha(self) -> bool:
        return self._captcha_before

    def screenshot(self, path: pathlib.Path) -> None:
        self.screenshots.append(path)
        path.write_bytes(b'png')

    def enter_code(self, code: str) -> None:
        if self.enter_code_error is not None:
            raise self.enter_code_error
        self.entered_codes.append(code)

    def submit(self, assisted: bool = False) -> form_browser.SubmitOutcome:
        self.submit_count += 1
        self.assisted_submits.append(assisted)
        if self.submit_error is not None:
            raise self.submit_error
        return self._outcomes.pop(0) if len(self._outcomes) > 1 else self._outcomes[0]


class FakeCodeSource:
    """Give a canned code (or none) and remember when the wait was asked for."""

    def __init__(self, code: str | None):
        self._code = code
        self.since_times: list[datetime.datetime] = []

    def wait_for_code(self, since: datetime.datetime) -> str | None:
        self.since_times.append(since)
        return self._code


class FakeFormOpener:
    """Open fake forms and remember the links; an `open_error` makes every opening fail."""

    def __init__(self, session: FakeFormSession, open_error: form_browser.FormError | None):
        self.session = session
        self.open_error = open_error
        self.urls: list[str] = []

    @contextlib.contextmanager
    def open_form(self, url: str):
        self.urls.append(url)
        if self.open_error is not None:
            raise self.open_error
        yield self.session


@pytest.fixture
def make_opener():
    def _make_opener(
        fields: list[form_reader.FormField] = FIELDS,
        captcha_before: bool = False,
        outcome: form_browser.SubmitOutcome | list[form_browser.SubmitOutcome] = form_browser.SubmitOutcome.SENT,
        open_error: form_browser.FormError | None = None,
        missing_required: list[str] = (),
    ) -> FakeFormOpener:
        session = FakeFormSession(
            fields=fields, captcha_before=captcha_before, outcome=outcome, missing_required=list(missing_required)
        )
        return FakeFormOpener(session=session, open_error=open_error)

    return _make_opener


@pytest.fixture
def job_store(tmp_path) -> store.JobStore:
    return store.JobStore(path=tmp_path / 'state.sqlite3')


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch) -> pathlib.Path:
    monkeypatch.setattr(settings, 'DATA_DIR', tmp_path / 'data')
    return tmp_path / 'data'


@pytest.fixture
def add_prepared_job(job_store):
    def _add_prepared_job(
        external_id: str = '1',
        company: str = 'Acme',
        source: models.SourceKind = models.SourceKind.GREENHOUSE,
        apply_url: str | None = None,
    ) -> models.Job:
        job = models.Job(
            source=source,
            company=company,
            external_id=external_id,
            title=f'Engineer {external_id}',
            location='Berlin, Germany',
            description='text',
            apply_url=apply_url or f'https://boards.greenhouse.io/{company.lower()}/jobs/{external_id}',
            score=80,
            reason='ok',
        )
        job_store.add(jobs=[job])
        job_store.mark_scored(job=job, score=80, reason='ok')
        files_dir = applications.files_dir(job_key=job.key)
        files_dir.mkdir(parents=True, exist_ok=True)
        (files_dir / applications.COVER_LETTER_NAME).write_text('Dear Acme team', encoding='utf-8')
        (files_dir / applications.COVER_LETTER_PDF_NAME).write_bytes(b'%PDF letter')
        job_store.mark_prepared(job=job, files_dir=files_dir)
        return job

    return _add_prepared_job


@pytest.fixture
def submit(job_store, make_fake_form_llm, make_profile):
    def _submit(
        opener: FakeFormOpener,
        mode: models.SubmitMode,
        fake_llm=None,
        deadline: run_deadline.RunDeadline | None = None,
        job_keys: list[str] = (),
        max_forms: int | None = None,
        code_source: FakeCodeSource | None = None,
        assisted: bool = False,
        announce=lambda message: None,
        min_company_employees: int | None = None,
    ) -> list[models.Application]:
        submitter = submit_command.Submitter(
            profile=make_profile(
                locations=[models.Location(country='Germany', visa_needed=True, min_salary_gross=90000)],
                min_company_employees=min_company_employees,
            ),
            cv_text='# Jane Doe',
            answers_text='',
            form_answers_text='first_name: Jane',
            job_store=job_store,
            llm_client=fake_llm or make_fake_form_llm(actions=FILL_ALL),
            opener=opener,
            mode=mode,
            deadline=deadline or run_deadline.RunDeadline(seconds=3600),
            job_keys=list(job_keys),
            max_forms=max_forms,
            code_source=code_source,
            assisted=assisted,
            announce=announce,
        )
        return submitter.run()

    return _submit


def _statuses(job_store: store.JobStore) -> list[models.JobStatus]:
    statuses = list(models.JobStatus)
    return [status for status in statuses for _ in job_store.with_status(statuses=[status])]


def test_dry_run_fills_the_form_takes_a_screenshot_and_never_submits(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks the dry run: the form is filled and shown, the job becomes filled, and nothing is sent."""
    # given
    add_prepared_job()
    opener = make_opener()

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.DRY_RUN)

    # then
    assert opener.urls == ['https://boards.greenhouse.io/acme/jobs/1']
    assert opener.session.submit_count == 0
    assert (application.status, application.mode) == (models.ApplicationStatus.FILLED, models.ApplicationMode.DRY_RUN)
    assert application.screenshot_path == settings.DATA_DIR / 'applications' / 'greenhouse-acme-1' / 'form.png'
    assert application.screenshot_path.read_bytes() == b'png'
    assert _statuses(job_store) == [models.JobStatus.FILLED]
    assert job_store.applications() == [application]


def test_submitting_off_does_nothing(submit, make_opener, add_prepared_job, job_store):
    """Checks the off switch: no form is opened and the job stays prepared."""
    # given
    add_prepared_job()
    opener = make_opener()

    # when
    applications = submit(opener=opener, mode=models.SubmitMode.OFF)

    # then
    assert (applications, opener.urls) == ([], [])
    assert _statuses(job_store) == [models.JobStatus.PREPARED]


def test_job_of_an_aggregator_goes_to_the_manual_queue_without_a_browser(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks that only jobs with a known form are filled; the others wait for the person with their link."""
    # given
    add_prepared_job(source=models.SourceKind.ARBEITNOW, apply_url='https://www.arbeitnow.com/jobs/acme-1')
    opener = make_opener()

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.DRY_RUN)

    # then
    assert opener.urls == []
    assert (application.status, application.reason) == (models.ApplicationStatus.MANUAL, 'apply on the site')
    assert application.apply_url == 'https://www.arbeitnow.com/jobs/acme-1'
    assert _statuses(job_store) == [models.JobStatus.MANUAL]


def test_apply_link_without_a_known_form_goes_to_the_manual_queue(submit, make_opener, add_prepared_job):
    """Checks that a company-hosted link, from which no form link can be built, is not opened."""
    # given
    add_prepared_job(apply_url='https://careers.acme.com/jobs?gh_jid=1')
    opener = make_opener()

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.DRY_RUN)

    # then
    assert opener.urls == []
    assert application.status == models.ApplicationStatus.MANUAL


def test_required_question_without_an_answer_goes_to_the_manual_queue_with_its_label(
    submit, make_opener, add_prepared_job, make_fake_form_llm
):
    """Checks that a question we cannot answer stops the job before anything is filled."""
    # given
    add_prepared_job()
    opener = make_opener()
    fake_llm = make_fake_form_llm(
        actions=[{'field_id': 'f1', 'action': 'upload_cv', 'value': ''}], unanswerable_required=['First name']
    )

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.DRY_RUN, fake_llm=fake_llm)

    # then
    assert (application.status, application.reason) == (models.ApplicationStatus.MANUAL, 'no answer for: First name')
    assert opener.session.fill_calls == []


def test_invented_number_in_a_typed_answer_goes_to_the_manual_queue(
    submit, make_opener, add_prepared_job, make_fake_form_llm
):
    """Checks that the fact check also covers answers typed into the form."""
    # given
    add_prepared_job()
    opener = make_opener()
    fake_llm = make_fake_form_llm(
        actions=[
            {'field_id': 'f0', 'action': 'fill', 'value': 'I have 15 years of experience'},
            {'field_id': 'f1', 'action': 'upload_cv', 'value': ''},
        ]
    )

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.DRY_RUN, fake_llm=fake_llm)

    # then
    assert (application.status, application.reason) == (models.ApplicationStatus.MANUAL, 'fact check failed: 15')
    assert opener.session.fill_calls == []


class FakePlansFormLlm:
    """Give one canned plan per form question, in order, and accept every claim check."""

    def __init__(self, plans: list[list[dict]], after_plan=lambda: None):
        self._plans = list(plans)
        self._after_plan = after_plan
        self.prompts: list[str] = []

    def ask_json(self, prompt: str, schema: dict) -> dict:
        if 'unsupported_claims' in schema['properties']:
            return {'unsupported_claims': []}
        self.prompts.append(prompt)
        actions = self._plans.pop(0)
        self._after_plan()
        return {'actions': actions, 'unanswerable_required': []}


INVENTED_NUMBER_PLAN = [
    {'field_id': 'f0', 'action': 'fill', 'value': 'I have 15 years of experience'},
    {'field_id': 'f1', 'action': 'upload_cv', 'value': ''},
]


def test_plan_that_fails_the_fact_check_is_made_once_more_and_the_second_plan_is_filled(
    submit, make_opener, add_prepared_job
):
    """Checks that one overclaim in the first plan does not stop a job when the second plan is clean."""
    # given
    add_prepared_job()
    opener = make_opener()
    fake_llm = FakePlansFormLlm(plans=[INVENTED_NUMBER_PLAN, FILL_ALL])

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.DRY_RUN, fake_llm=fake_llm)

    # then
    assert application.status == models.ApplicationStatus.FILLED
    assert len(fake_llm.prompts) == 2
    assert '- 15' in fake_llm.prompts[1]
    assert len(opener.session.fill_calls) == 1


def test_two_plans_that_fail_the_fact_check_go_to_the_manual_queue_with_the_problems_of_the_second(
    submit, make_opener, add_prepared_job
):
    """Checks that only a second failure counts and its problems are the reason."""
    # given
    add_prepared_job()
    opener = make_opener()
    second_plan = [
        {'field_id': 'f0', 'action': 'fill', 'value': 'I have 17 years of experience'},
        {'field_id': 'f1', 'action': 'upload_cv', 'value': ''},
    ]
    fake_llm = FakePlansFormLlm(plans=[INVENTED_NUMBER_PLAN, second_plan])

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.DRY_RUN, fake_llm=fake_llm)

    # then
    assert (application.status, application.reason) == (models.ApplicationStatus.MANUAL, 'fact check failed: 17')
    assert opener.session.fill_calls == []


def test_missing_answer_for_a_required_field_is_not_planned_again(
    submit, make_opener, add_prepared_job, make_fake_form_llm
):
    """Checks that a question nobody can answer costs one plan, as another try cannot help."""
    # given
    add_prepared_job()
    opener = make_opener()
    fake_llm = make_fake_form_llm(
        actions=[{'field_id': 'f1', 'action': 'upload_cv', 'value': ''}], unanswerable_required=['First name']
    )

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.DRY_RUN, fake_llm=fake_llm)

    # then
    assert (application.status, application.reason) == (models.ApplicationStatus.MANUAL, 'no answer for: First name')
    assert len(fake_llm.prompts) == 1


def test_plan_that_fails_the_fact_check_is_not_made_again_after_the_deadline(submit, make_opener, add_prepared_job):
    """Checks that the retry makes no new LLM call once the run deadline has passed."""
    # given
    add_prepared_job()
    opener = make_opener()
    now = [0.0]
    deadline = run_deadline.RunDeadline(seconds=10, clock=lambda: now[0])
    fake_llm = FakePlansFormLlm(plans=[INVENTED_NUMBER_PLAN, FILL_ALL], after_plan=lambda: now.__setitem__(0, 100.0))

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.DRY_RUN, fake_llm=fake_llm, deadline=deadline)

    # then
    assert (application.status, application.reason) == (models.ApplicationStatus.MANUAL, 'fact check failed: 15')
    assert len(fake_llm.prompts) == 1


def test_captcha_before_submit_goes_to_the_manual_queue_and_is_not_submitted(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks that a captcha is never bypassed, even in auto mode."""
    # given
    add_prepared_job()
    opener = make_opener(captcha_before=True)

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.AUTO)

    # then
    assert (application.status, application.reason) == (models.ApplicationStatus.MANUAL, 'captcha')
    assert opener.session.submit_count == 0
    assert _statuses(job_store) == [models.JobStatus.MANUAL]


def test_auto_mode_submits_and_records_a_sent_application(submit, make_opener, add_prepared_job, job_store):
    """Checks the auto path: the form is sent, the screenshot is taken after it, the job becomes sent."""
    # given
    add_prepared_job()
    opener = make_opener()

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.AUTO)

    # then
    assert opener.session.submit_count == 1
    assert application.status == models.ApplicationStatus.SENT
    assert application.screenshot_path.name == 'submitted.png'
    assert _statuses(job_store) == [models.JobStatus.SENT]


def test_prepared_job_of_a_company_without_a_stored_size_is_not_sent_when_the_profile_has_a_minimum(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks the send step: a company the size check could not answer gets no application in this run."""
    # given
    unchecked_job = add_prepared_job(external_id='1', company='Acme')
    checked_job = add_prepared_job(external_id='2', company='Globex')
    job_store.save_company_size(company='globex', size=models.CompanySize(employees=300, evidence='known'))

    # when
    [application] = submit(opener=make_opener(), mode=models.SubmitMode.AUTO, min_company_employees=150)

    # then
    assert application.job_key == checked_job.key
    assert job_store.job_state(job_key=unchecked_job.key)[0] == models.JobStatus.PREPARED


def test_prepared_job_of_a_company_below_a_raised_minimum_is_not_sent(submit, make_opener, add_prepared_job, job_store):
    """Checks the send step itself: a minimum raised after the night run stops a small company before the next run."""
    # given
    small_company_job = add_prepared_job(external_id='1', company='Acme')
    big_company_job = add_prepared_job(external_id='2', company='Globex')
    job_store.save_company_size(company='acme', size=models.CompanySize(employees=120, evidence='known'))
    job_store.save_company_size(company='globex', size=models.CompanySize(employees=300, evidence='known'))

    # when
    [application] = submit(opener=make_opener(), mode=models.SubmitMode.AUTO, min_company_employees=150)

    # then
    assert application.job_key == big_company_job.key
    assert job_store.job_state(job_key=small_company_job.key)[0] == models.JobStatus.PREPARED


def test_captcha_after_the_click_is_failed_and_goes_to_the_manual_queue_without_counting_for_limits(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks that a challenge after the click is not sent, is not retried and does not use the daily cap."""
    # given
    add_prepared_job()
    opener = make_opener(outcome=form_browser.SubmitOutcome.CAPTCHA)

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.AUTO)

    # then
    assert (application.status, application.reason) == (models.ApplicationStatus.FAILED, 'captcha')
    assert _statuses(job_store) == [models.JobStatus.MANUAL]
    assert job_store.with_status(statuses=[models.JobStatus.MANUAL])[0].reason == 'captcha'
    assert submit_command.daily_cap_reached(sent_applications=job_store.applications(), now=datetime.datetime.now(tz=datetime.timezone.utc)) is False


def test_validation_message_after_the_click_is_failed_and_the_job_stays_prepared_until_the_third_strike(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks that a refused form is not counted as sent, and the job is retried like any form error."""
    # given
    add_prepared_job()
    statuses_after_each_run = []

    # when
    for _ in range(3):
        opener = make_opener(outcome=form_browser.SubmitOutcome.INVALID)
        [application] = submit(opener=opener, mode=models.SubmitMode.AUTO)
        statuses_after_each_run.append(_statuses(job_store)[0])

    # then
    assert application.status == models.ApplicationStatus.FAILED
    assert statuses_after_each_run == [models.JobStatus.PREPARED, models.JobStatus.PREPARED, models.JobStatus.MANUAL]
    assert [recorded.status for recorded in job_store.applications()] == [models.ApplicationStatus.FAILED]
    assert submit_command.daily_cap_reached(sent_applications=job_store.applications(), now=datetime.datetime.now(tz=datetime.timezone.utc)) is False


def test_email_code_step_is_filled_with_the_code_from_the_mailbox_and_the_form_is_sent(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks that a code step after the first click is answered with the mailed code and the second click sends."""
    # given
    add_prepared_job()
    opener = make_opener(outcome=[form_browser.SubmitOutcome.CODE_NEEDED, form_browser.SubmitOutcome.SENT])
    code_source = FakeCodeSource(code='Ab3dE9fG')

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.AUTO, code_source=code_source)

    # then
    assert (application.status, opener.session.entered_codes, opener.session.submit_count) == (
        models.ApplicationStatus.SENT,
        ['Ab3dE9fG'],
        2,
    )
    assert _statuses(job_store) == [models.JobStatus.SENT]


def test_email_code_is_waited_for_from_the_time_of_the_click(submit, make_opener, add_prepared_job):
    """Checks that only mail that arrives after the click can be used, so an old code is never typed."""
    # given
    add_prepared_job()
    opener = make_opener(outcome=[form_browser.SubmitOutcome.CODE_NEEDED, form_browser.SubmitOutcome.SENT])
    code_source = FakeCodeSource(code='Ab3dE9fG')
    before = datetime.datetime.now(tz=datetime.timezone.utc)

    # when
    submit(opener=opener, mode=models.SubmitMode.AUTO, code_source=code_source)

    # then
    [since] = code_source.since_times
    assert before <= since <= datetime.datetime.now(tz=datetime.timezone.utc)


@pytest.mark.parametrize('code_source', [FakeCodeSource(code=None), None])
def test_email_code_step_without_a_code_is_failed_and_the_job_goes_back_to_prepared(
    submit, make_opener, add_prepared_job, job_store, code_source
):
    """Checks that no mail code (feature off or mail late) sends nothing, gives a strike and keeps limits free."""
    # given
    add_prepared_job()
    opener = make_opener(outcome=form_browser.SubmitOutcome.CODE_NEEDED)

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.AUTO, code_source=code_source)

    # then
    assert (application.status, application.reason) == (models.ApplicationStatus.FAILED, 'e-mail code needed')
    assert (opener.session.entered_codes, opener.session.submit_count) == ([], 1)
    assert _statuses(job_store) == [models.JobStatus.PREPARED]
    assert job_store.add_submit_failure(job=job_store.with_status(statuses=[models.JobStatus.PREPARED])[0]) == 2
    assert submit_command.daily_cap_reached(sent_applications=job_store.applications(), now=datetime.datetime.now(tz=datetime.timezone.utc)) is False


def test_wrong_email_code_is_failed_and_the_job_goes_back_to_prepared(submit, make_opener, add_prepared_job, job_store):
    """Checks that a refused code is not counted as sent and the job is tried again later."""
    # given
    add_prepared_job()
    opener = make_opener(outcome=[form_browser.SubmitOutcome.CODE_NEEDED, form_browser.SubmitOutcome.INVALID])

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.AUTO, code_source=FakeCodeSource(code='WrongOne'))

    # then
    assert (application.status, application.reason) == (models.ApplicationStatus.FAILED, 'the form needs corrections')
    assert _statuses(job_store) == [models.JobStatus.PREPARED]


def test_code_that_cannot_be_typed_is_failed_not_unconfirmed(submit, make_opener, add_prepared_job, job_store):
    """Checks that a failure to type the code, which happens before the second click, never counts as a possible send."""
    # given
    add_prepared_job()
    opener = make_opener(outcome=form_browser.SubmitOutcome.CODE_NEEDED)
    opener.session.enter_code_error = form_browser.FormError('cannot enter the e-mail code: Error')

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.AUTO, code_source=FakeCodeSource(code='Ab3dE9fG'))

    # then
    assert application.status == models.ApplicationStatus.FAILED
    assert _statuses(job_store) == [models.JobStatus.PREPARED]


def test_required_field_that_could_not_be_filled_goes_to_the_manual_queue_and_is_not_submitted(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks that the form is never sent with an empty required field, and the job is not counted as unconfirmed."""
    # given
    add_prepared_job()
    opener = make_opener(missing_required=['Location', 'Will you relocate?'])

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.AUTO)

    # then
    assert (application.status, application.reason) == (
        models.ApplicationStatus.MANUAL,
        'unknown question: Location; Will you relocate?',
    )
    assert opener.session.submit_count == 0
    assert _statuses(job_store) == [models.JobStatus.MANUAL]


def test_cookie_notice_is_dismissed_before_the_form_is_read(submit, make_opener, add_prepared_job):
    """Checks that the notice is handled first, because it can cover the fields."""
    # given
    add_prepared_job()
    opener = make_opener()

    # when
    submit(opener=opener, mode=models.SubmitMode.DRY_RUN)

    # then
    assert opener.session.cookie_banner_dismissed is True


def test_missing_confirmation_is_unconfirmed_and_waits_for_the_person(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks that an unconfirmed submit is not retried by itself, because the form may have been sent."""
    # given
    add_prepared_job()
    opener = make_opener(outcome=form_browser.SubmitOutcome.NO_CONFIRMATION)

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.AUTO)

    # then
    assert application.status == models.ApplicationStatus.UNCONFIRMED
    assert _statuses(job_store) == [models.JobStatus.MANUAL]
    assert job_store.with_status(statuses=[models.JobStatus.MANUAL])[0].reason == 'no confirmation after submit'


def test_form_that_cannot_be_opened_is_a_failed_application(submit, make_opener, add_prepared_job):
    """Checks that a browser error is recorded with its reason and does not stop the run."""
    # given
    add_prepared_job()
    opener = make_opener(open_error=form_browser.FormError('cannot open the form: TimeoutError'))

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.DRY_RUN)

    # then
    assert (application.status, application.reason) == (
        models.ApplicationStatus.FAILED,
        'cannot open the form: TimeoutError',
    )


def test_cover_letter_file_field_gets_the_pdf_made_in_the_prepare_step(submit, make_opener, add_prepared_job, make_fake_form_llm):
    """Checks that the form gets the ready letter PDF, so no second browser page is opened for it."""
    # given
    add_prepared_job()
    fields = [
        *FIELDS,
        form_reader.FormField(field_id='f2', label='Cover letter', kind=form_reader.FieldKind.FILE, required=False),
    ]
    opener = make_opener(fields=fields)
    fake_llm = make_fake_form_llm(
        actions=[*FILL_ALL, {'field_id': 'f2', 'action': 'upload_cover_letter', 'value': ''}]
    )

    # when
    submit(opener=opener, mode=models.SubmitMode.DRY_RUN, fake_llm=fake_llm)

    # then
    [(_, cv_path, cover_letter_path)] = opener.session.fill_calls
    assert cv_path.name == 'cv.pdf'
    assert cover_letter_path.name == 'cover_letter.pdf'
    assert cover_letter_path.read_bytes() == b'%PDF letter'


def test_filled_job_is_not_filled_again_in_dry_run_but_is_sent_in_auto_mode(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks the two-step flow: a dry run fills once, a later auto run fills it again and sends it."""
    # given
    add_prepared_job()
    submit(opener=make_opener(), mode=models.SubmitMode.DRY_RUN)

    # when
    dry_run_again = submit(opener=make_opener(), mode=models.SubmitMode.DRY_RUN)
    auto_run = submit(opener=make_opener(), mode=models.SubmitMode.AUTO)

    # then
    assert dry_run_again == []
    assert [application.status for application in auto_run] == [models.ApplicationStatus.SENT]


def test_llm_failures_in_a_row_stop_submitting(
    submit, make_opener, add_prepared_job, make_fake_form_llm, job_store, monkeypatch
):
    """Checks that a hit subscription limit stops the run and leaves the jobs prepared for the next one."""
    # given
    monkeypatch.setattr(settings, 'MAX_LLM_FAILURES_IN_ROW', 2)
    for external_id in ('1', '2', '3'):
        add_prepared_job(external_id=external_id, company=f'Company{external_id}')
    fake_llm = make_fake_form_llm(error=llm.LlmError('limit'))

    # when
    applications = submit(opener=make_opener(), mode=models.SubmitMode.DRY_RUN, fake_llm=fake_llm)

    # then
    assert applications == []
    assert len(fake_llm.prompts) == 2
    assert _statuses(job_store) == [models.JobStatus.PREPARED] * 3


def _sent_application(
    job_store,
    company: str,
    attempted_at: datetime.datetime,
    job_key: str,
    status: models.ApplicationStatus = models.ApplicationStatus.SENT,
    apply_url: str = 'https://example.com',
) -> None:
    job_store.save_application(
        application=models.Application(
            job_key=job_key,
            company=company,
            title='Old job',
            source=models.SourceKind.GREENHOUSE,
            apply_url=apply_url,
            mode=models.ApplicationMode.AUTO,
            status=status,
            attempted_at=attempted_at,
        )
    )


def test_daily_cap_stops_auto_mode_without_opening_any_form(
    submit, make_opener, add_prepared_job, job_store, monkeypatch
):
    """Checks the daily cap: the form is not even opened, and the job waits for the next day."""
    # given
    monkeypatch.setattr(settings, 'MAX_APPLICATIONS_PER_DAY', 1)
    _sent_application(job_store, 'Globex', datetime.datetime.now(tz=datetime.timezone.utc), job_key='ashby:globex:9')
    add_prepared_job()
    opener = make_opener()

    # when
    applications = submit(opener=opener, mode=models.SubmitMode.AUTO)

    # then
    assert (applications, opener.urls) == ([], [])
    assert _statuses(job_store) == [models.JobStatus.PREPARED]


def test_daily_cap_counts_the_applications_sent_in_the_same_run(
    submit, make_opener, add_prepared_job, job_store, monkeypatch
):
    """Checks that the cap holds inside one run: the second job waits after the first one is sent."""
    # given
    monkeypatch.setattr(settings, 'MAX_APPLICATIONS_PER_DAY', 1)
    add_prepared_job(external_id='1', company='Acme')
    add_prepared_job(external_id='2', company='Globex')

    # when
    applications = submit(opener=make_opener(), mode=models.SubmitMode.AUTO)

    # then
    assert len(applications) == 1
    assert _statuses(job_store).count(models.JobStatus.PREPARED) == 1


def test_application_from_yesterday_does_not_count_for_the_daily_cap(
    submit, make_opener, add_prepared_job, job_store, monkeypatch
):
    """Checks that the cap is per UTC day, so yesterday's applications do not block today."""
    # given
    monkeypatch.setattr(settings, 'MAX_APPLICATIONS_PER_DAY', 1)
    _sent_application(job_store, 'Globex', datetime.datetime.now(tz=datetime.timezone.utc) - datetime.timedelta(days=1, minutes=1), job_key='a:g:9')
    add_prepared_job()

    # when
    applications = submit(opener=make_opener(), mode=models.SubmitMode.AUTO)

    # then
    assert [application.status for application in applications] == [models.ApplicationStatus.SENT]


def test_company_cooldown_skips_the_job_ignoring_case_and_the_next_company_is_sent(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks the cooldown: a second application to the same company is left for later, others go on."""
    # given
    _sent_application(job_store, 'ACME', datetime.datetime.now(tz=datetime.timezone.utc) - datetime.timedelta(days=5), job_key='a:acme:9')
    add_prepared_job(external_id='1', company='Acme')
    add_prepared_job(external_id='2', company='Globex')
    opener = make_opener()

    # when
    applications = submit(opener=opener, mode=models.SubmitMode.AUTO)

    # then
    assert [application.company for application in applications] == ['Globex']
    assert opener.urls == ['https://boards.greenhouse.io/globex/jobs/2']
    assert [job.company for job in job_store.with_status(statuses=[models.JobStatus.PREPARED])] == ['Acme']


def test_company_is_open_again_after_the_cooldown(submit, make_opener, add_prepared_job, job_store, monkeypatch):
    """Checks that the cooldown ends: the company can get a new application after the set days."""
    # given
    monkeypatch.setattr(settings, 'COMPANY_COOLDOWN_DAYS', 30)
    _sent_application(job_store, 'Acme', datetime.datetime.now(tz=datetime.timezone.utc) - datetime.timedelta(days=31), job_key='a:acme:9')
    add_prepared_job(company='Acme')

    # when
    applications = submit(opener=make_opener(), mode=models.SubmitMode.AUTO)

    # then
    assert [application.status for application in applications] == [models.ApplicationStatus.SENT]


def test_two_jobs_of_one_company_get_only_one_application_in_a_run(submit, make_opener, add_prepared_job, job_store):
    """Checks that the cooldown also holds inside one run."""
    # given
    add_prepared_job(external_id='1', company='Acme')
    add_prepared_job(external_id='2', company='Acme')

    # when
    applications = submit(opener=make_opener(), mode=models.SubmitMode.AUTO)

    # then
    assert len(applications) == 1


def test_per_run_cap_leaves_the_other_jobs_prepared(submit, make_opener, add_prepared_job, job_store, monkeypatch):
    """Checks that a run fills at most the cap of forms, also in dry run."""
    # given
    monkeypatch.setattr(settings, 'MAX_SUBMITS_PER_RUN', 2)
    for external_id in ('1', '2', '3'):
        add_prepared_job(external_id=external_id, company=f'Company{external_id}')
    opener = make_opener()

    # when
    applications = submit(opener=opener, mode=models.SubmitMode.DRY_RUN)

    # then
    assert len(applications) == 2
    assert len(opener.urls) == 2
    assert _statuses(job_store).count(models.JobStatus.PREPARED) == 1


def test_per_run_cap_counts_sent_forms_in_auto_mode(submit, make_opener, add_prepared_job, job_store, monkeypatch):
    """Checks that sent forms use the slots of the per-run cap."""
    # given
    monkeypatch.setattr(settings, 'MAX_SUBMITS_PER_RUN', 2)
    for external_id in ('1', '2', '3'):
        add_prepared_job(external_id=external_id, company=f'Company{external_id}')
    opener = make_opener()

    # when
    applications = submit(opener=opener, mode=models.SubmitMode.AUTO)

    # then
    assert [application.status for application in applications] == [models.ApplicationStatus.SENT] * 2
    assert _statuses(job_store).count(models.JobStatus.PREPARED) == 1


@pytest.mark.parametrize(
    'opener_options',
    [{'captcha_before': True}, {'outcome': form_browser.SubmitOutcome.CAPTCHA}, {'missing_required': ['School']}],
)
def test_forms_that_send_nothing_leave_the_per_run_cap_free(
    submit, make_opener, add_prepared_job, monkeypatch, opener_options
):
    """Checks that a form that stopped before or at the click uses no slot, so the next jobs of the run still get one."""
    # given
    monkeypatch.setattr(settings, 'MAX_SUBMITS_PER_RUN', 2)
    for external_id in ('1', '2', '3'):
        add_prepared_job(external_id=external_id, company=f'Company{external_id}')
    opener = make_opener(**opener_options)

    # when
    applications = submit(opener=opener, mode=models.SubmitMode.AUTO)

    # then
    assert len(applications) == 3
    assert len(opener.urls) == 3


def test_dry_run_ignores_the_daily_cap(submit, make_opener, add_prepared_job, monkeypatch):
    """Checks that the daily cap guards only real sending; a dry run still shows the form."""
    # given
    monkeypatch.setattr(settings, 'MAX_APPLICATIONS_PER_DAY', 0)
    add_prepared_job(company='Acme')

    # when
    applications = submit(opener=make_opener(), mode=models.SubmitMode.DRY_RUN)

    # then
    assert [application.status for application in applications] == [models.ApplicationStatus.FILLED]


def test_dry_run_skips_a_company_with_a_sent_application_in_the_cooldown(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks that a dry run respects the cooldown too, so it shows forms of other companies."""
    # given
    _sent_application(job_store, 'Acme', datetime.datetime.now(tz=datetime.timezone.utc), job_key='a:acme:9')
    add_prepared_job(external_id='1', company='Acme')
    add_prepared_job(external_id='2', company='Globex')

    # when
    applications = submit(opener=make_opener(), mode=models.SubmitMode.DRY_RUN)

    # then
    assert [application.company for application in applications] == ['Globex']


def test_dry_run_treats_a_filled_form_as_cooldown_but_auto_mode_does_not(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks that a filled form only spreads dry runs over companies and never blocks real sending."""
    # given
    _sent_application(
        job_store,
        'Acme',
        datetime.datetime.now(tz=datetime.timezone.utc),
        job_key='a:acme:9',
        status=models.ApplicationStatus.FILLED,
    )
    add_prepared_job(external_id='1', company='Acme')

    # when
    dry_run_applications = submit(opener=make_opener(), mode=models.SubmitMode.DRY_RUN)
    auto_applications = submit(opener=make_opener(), mode=models.SubmitMode.AUTO)

    # then
    assert dry_run_applications == []
    assert [application.status for application in auto_applications] == [models.ApplicationStatus.SENT]


def test_company_names_are_compared_trimmed_for_the_cooldown(submit, make_opener, add_prepared_job, job_store):
    """Checks that spaces around a company name do not hide a recent application."""
    # given
    _sent_application(job_store, '  acme ', datetime.datetime.now(tz=datetime.timezone.utc), job_key='a:acme:9')
    add_prepared_job(company='Acme')
    opener = make_opener()

    # when
    applications = submit(opener=opener, mode=models.SubmitMode.AUTO)

    # then
    assert applications == []
    assert opener.urls == []


def test_dry_run_opens_only_one_form_per_company_in_a_run(submit, make_opener, add_prepared_job):
    """Checks that two jobs of one company never get two forms in one run, also when none is recorded as sent."""
    # given
    add_prepared_job(external_id='1', company='Acme')
    add_prepared_job(external_id='2', company='ACME')
    opener = make_opener()

    # when
    applications = submit(opener=opener, mode=models.SubmitMode.DRY_RUN)

    # then
    assert len(applications) == 1
    assert len(opener.urls) == 1


def test_job_with_the_apply_link_of_an_applied_vacancy_is_skipped_ignoring_url_noise(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks that the same vacancy under another job key never gets a second application."""
    # given
    _sent_application(
        job_store,
        'OldName',
        datetime.datetime.now(tz=datetime.timezone.utc) - datetime.timedelta(days=90),
        job_key='lever:other:9',
        status=models.ApplicationStatus.FILLED,
        apply_url='https://Boards.Greenhouse.io/acme/jobs/1/?utm_source=x#apply',
    )
    add_prepared_job(external_id='1', company='Acme', apply_url='http://boards.greenhouse.io/acme/jobs/1')
    add_prepared_job(external_id='2', company='Globex')
    opener = make_opener()

    # when
    applications = submit(opener=opener, mode=models.SubmitMode.AUTO)

    # then
    assert [application.company for application in applications] == ['Globex']
    assert opener.urls == ['https://boards.greenhouse.io/globex/jobs/2']


def test_manual_application_of_another_job_does_not_block_the_same_apply_link(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks that only filled, sent and unconfirmed applications block a vacancy, not a manual one."""
    # given
    _sent_application(
        job_store,
        'OldName',
        datetime.datetime.now(tz=datetime.timezone.utc),
        job_key='lever:other:9',
        status=models.ApplicationStatus.MANUAL,
        apply_url='https://boards.greenhouse.io/acme/jobs/1',
    )
    add_prepared_job(external_id='1', company='Acme')

    # when
    applications = submit(opener=make_opener(), mode=models.SubmitMode.AUTO)

    # then
    assert [application.status for application in applications] == [models.ApplicationStatus.SENT]


def test_crash_after_the_click_is_not_sent_again_in_the_next_run(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks that the submit is saved before the click, so a killed run cannot send the form twice."""

    # given
    class CrashingSession(FakeFormSession):
        def submit(self, assisted: bool = False) -> form_browser.SubmitOutcome:
            self.submit_count += 1
            raise SystemExit

    add_prepared_job()
    crashing_opener = FakeFormOpener(
        session=CrashingSession(fields=FIELDS, captcha_before=False, outcome=form_browser.SubmitOutcome.SENT),
        open_error=None,
    )
    next_opener = make_opener()

    # when
    with pytest.raises(SystemExit):
        submit(opener=crashing_opener, mode=models.SubmitMode.AUTO)
    submit(opener=next_opener, mode=models.SubmitMode.AUTO)

    # then
    assert next_opener.urls == []
    assert [application.status for application in job_store.applications()] == [
        models.ApplicationStatus.UNCONFIRMED
    ]
    assert _statuses(job_store) == [models.JobStatus.MANUAL]


def test_unconfirmed_submit_blocks_the_next_job_of_the_same_company(submit, make_opener, add_prepared_job):
    """Checks that a submit that may have been sent counts for the company cooldown."""
    # given
    add_prepared_job(external_id='1')
    add_prepared_job(external_id='2')
    opener = make_opener(outcome=form_browser.SubmitOutcome.NO_CONFIRMATION)

    # when
    submit(opener=opener, mode=models.SubmitMode.AUTO)

    # then
    assert opener.urls == ['https://boards.greenhouse.io/acme/jobs/1']


def test_unconfirmed_submit_counts_for_the_daily_cap(submit, make_opener, add_prepared_job, monkeypatch):
    """Checks that submits without a clear result use up the daily cap."""
    # given
    monkeypatch.setattr(settings, 'MAX_APPLICATIONS_PER_DAY', 1)
    add_prepared_job(external_id='1', company='Acme')
    add_prepared_job(external_id='2', company='Globex')
    opener = make_opener(outcome=form_browser.SubmitOutcome.NO_CONFIRMATION)

    # when
    submit(opener=opener, mode=models.SubmitMode.AUTO)

    # then
    assert len(opener.urls) == 1


def test_browser_error_during_the_click_is_unconfirmed_and_counts_for_the_limits(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks that an error after the click started is not a plain failure, because the form may have gone out."""

    # given
    class FailingClickSession(FakeFormSession):
        def submit(self, assisted: bool = False) -> form_browser.SubmitOutcome:
            raise form_browser.FormError('cannot click submit: Error')

    add_prepared_job(external_id='1')
    add_prepared_job(external_id='2')
    opener = FakeFormOpener(
        session=FailingClickSession(fields=FIELDS, captcha_before=False, outcome=form_browser.SubmitOutcome.SENT),
        open_error=None,
    )

    # when
    submit(opener=opener, mode=models.SubmitMode.AUTO)

    # then
    assert [application.status for application in job_store.applications()] == [
        models.ApplicationStatus.UNCONFIRMED
    ]
    assert opener.urls == ['https://boards.greenhouse.io/acme/jobs/1']


def test_form_error_before_the_click_keeps_the_job_prepared_until_the_third_failed_run(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks that one broken page does not close the job for good, but a form that keeps failing does."""
    # given
    add_prepared_job()
    statuses_after_each_run = []

    # when
    for _ in range(3):
        opener = make_opener(open_error=form_browser.FormError('cannot open the form: TimeoutError'))
        submit(opener=opener, mode=models.SubmitMode.AUTO)
        statuses_after_each_run.append(_statuses(job_store)[0])

    # then
    assert statuses_after_each_run == [
        models.JobStatus.PREPARED,
        models.JobStatus.PREPARED,
        models.JobStatus.MANUAL,
    ]
    assert job_store.with_status(statuses=[models.JobStatus.MANUAL])[0].reason == (
        'failed: cannot open the form: TimeoutError'
    )


def test_form_errors_in_a_row_stop_the_submit_stage(submit, make_opener, add_prepared_job):
    """Checks that a broken browser does not make the run try every job."""
    # given
    for number in range(5):
        add_prepared_job(external_id=str(number), company=f'Company{number}')
    opener = make_opener(open_error=form_browser.FormError('cannot open the form: TimeoutError'))

    # when
    submit(opener=opener, mode=models.SubmitMode.AUTO)

    # then
    assert len(opener.urls) == settings.MAX_LLM_FAILURES_IN_ROW


def test_page_that_is_not_an_ats_form_goes_to_the_manual_queue_without_a_failure(
    submit, add_prepared_job, job_store
):
    """Checks that a redirect to a non-form page is manual at once and does not count as a form error."""

    # given
    class NotAFormOpener:
        @contextlib.contextmanager
        def open_form(self, url: str):
            raise form_browser.NotAnAtsFormError
            yield

    job = add_prepared_job()

    # when
    [application] = submit(opener=NotAFormOpener(), mode=models.SubmitMode.AUTO)

    # then
    assert (application.status, application.reason) == (
        models.ApplicationStatus.MANUAL,
        submit_command.NOT_AN_ATS_FORM_REASON,
    )
    assert _statuses(job_store) == [models.JobStatus.MANUAL]
    assert job_store.add_submit_failure(job=job) == 1


class FirstJobClosedOpener:
    """Raise `JobClosedError` for the first link, then open the wrapped opener."""

    def __init__(self, opener: FakeFormOpener):
        self.opener = opener
        self.calls = 0

    @contextlib.contextmanager
    def open_form(self, url: str):
        self.calls += 1
        if self.calls == 1:
            raise form_browser.JobClosedError
        with self.opener.open_form(url=url) as session:
            yield session


def test_closed_job_is_rejected_without_a_failure_and_the_other_jobs_go_on(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks that a closed job is rejected at once, is not retried, and does not stop the next job."""
    # given
    closed_job = add_prepared_job(external_id='1', company='Acme')
    add_prepared_job(external_id='2', company='Globex')
    opener = FirstJobClosedOpener(opener=make_opener())

    # when
    applications_done = submit(opener=opener, mode=models.SubmitMode.AUTO)

    # then
    assert [(item.status, item.reason) for item in applications_done] == [
        (models.ApplicationStatus.MANUAL, submit_command.JOB_CLOSED_REASON),
        (models.ApplicationStatus.SENT, None),
    ]
    assert _statuses(job_store) == [models.JobStatus.REJECTED, models.JobStatus.SENT]
    assert job_store.add_submit_failure(job=closed_job) == 1


def test_closed_job_found_while_planning_for_the_phone_is_rejected_with_the_reason(
    job_store, add_prepared_job, make_fake_form_llm, make_profile
):
    """Checks that the night planning rejects a closed job instead of queueing it for the person."""
    # given
    job = add_prepared_job()
    submitter = submit_command.Submitter(
        profile=make_profile(),
        cv_text='# Jane Doe',
        answers_text='',
        form_answers_text='first_name: Jane',
        job_store=job_store,
        llm_client=make_fake_form_llm(actions=FILL_ALL),
        opener=FirstJobClosedOpener(opener=None),
        mode=models.SubmitMode.DRY_RUN,
        deadline=run_deadline.RunDeadline(seconds=3600),
    )

    # when
    application = submitter.plan_for_phone(job=job)

    # then
    assert (application.status, application.reason) == (
        models.ApplicationStatus.MANUAL,
        submit_command.JOB_CLOSED_REASON,
    )
    assert _statuses(job_store) == [models.JobStatus.REJECTED]
    assert job_store.add_submit_failure(job=job) == 1


def test_answer_that_the_facts_do_not_support_goes_to_the_manual_queue(
    submit, make_opener, add_prepared_job, make_fake_form_llm, job_store
):
    """Checks that an invented pick or typed claim stops the application before the form is filled."""
    # given
    add_prepared_job()
    opener = make_opener()
    fake_llm = make_fake_form_llm(actions=FILL_ALL, unsupported_claims=['First name: Jane'])

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.AUTO, fake_llm=fake_llm)

    # then
    assert (application.status, application.reason) == (
        models.ApplicationStatus.MANUAL,
        'fact check failed: First name: Jane',
    )
    assert opener.session.fill_calls == []
    assert opener.session.submit_count == 0


def test_expired_deadline_starts_no_form(submit, make_opener, add_prepared_job, job_store):
    """Checks that a late run opens no new form, so it ends before the service timeout kills it."""
    # given
    add_prepared_job()
    opener = make_opener()

    # when
    applications = submit(
        opener=opener, mode=models.SubmitMode.AUTO, deadline=run_deadline.RunDeadline(seconds=0)
    )

    # then
    assert applications == []
    assert opener.urls == []
    assert _statuses(job_store) == [models.JobStatus.PREPARED]


def test_only_the_named_jobs_are_submitted(submit, make_opener, add_prepared_job):
    """Checks that the submit command can aim at chosen jobs and leaves the others prepared."""
    # given
    add_prepared_job(external_id='1', company='Acme')
    chosen = add_prepared_job(external_id='2', company='Globex')
    opener = make_opener()

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.DRY_RUN, job_keys=[chosen.key])

    # then
    assert application.job_key == chosen.key
    assert opener.urls == ['https://boards.greenhouse.io/globex/jobs/2']


def test_form_limit_of_the_caller_wins_over_the_default_cap(submit, make_opener, add_prepared_job):
    """Checks that the submit command opens no more forms than asked for."""
    # given
    for number, company in enumerate(['Acme', 'Globex', 'Initech']):
        add_prepared_job(external_id=str(number), company=company)
    opener = make_opener()

    # when
    applications = submit(opener=opener, mode=models.SubmitMode.DRY_RUN, max_forms=2)

    # then
    assert len(applications) == 2


def test_submit_button_that_cannot_be_clicked_is_not_sent_and_does_not_block_the_company(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks that a click that never happened frees the company and puts the job back in the queue."""

    # given
    class UnclickableSession(FakeFormSession):
        def submit(self, assisted: bool = False) -> form_browser.SubmitOutcome:
            raise form_browser.SubmitNotClickedError("cannot click submit: TimeoutError")

    add_prepared_job(external_id='1')
    add_prepared_job(external_id='2')
    opener = FakeFormOpener(
        session=UnclickableSession(fields=FIELDS, captcha_before=False, outcome=form_browser.SubmitOutcome.SENT),
        open_error=None,
    )

    # when
    submit(opener=opener, mode=models.SubmitMode.AUTO)

    # then
    assert [application.status for application in job_store.applications()] == [models.ApplicationStatus.FAILED]
    assert models.JobStatus.PREPARED in _statuses(job_store)


def test_jobs_of_sources_that_are_not_auto_are_handed_over_without_opening_a_form(
    submit, make_opener, add_prepared_job, job_store
):
    """Checks that Ashby and Lever jobs, which show a captcha, are never opened by the server but go to the person."""
    # given
    add_prepared_job(
        company='Globex', source=models.SourceKind.ASHBY, apply_url='https://jobs.ashbyhq.com/globex/abc'
    )
    add_prepared_job(company='Initech', source=models.SourceKind.LEVER, apply_url='https://jobs.lever.co/initech/abc')
    opener = make_opener()

    # when
    applications_made = submit(opener=opener, mode=models.SubmitMode.AUTO)

    # then
    assert [(item.status, item.reason) for item in applications_made] == [
        (models.ApplicationStatus.MANUAL, submit_command.CAPTCHA_REASON)
    ] * 2
    assert (opener.urls, _statuses(job_store)) == ([], [models.JobStatus.MANUAL, models.JobStatus.MANUAL])


@pytest.mark.parametrize('mode', [models.SubmitMode.DRY_RUN, models.SubmitMode.AUTO])
def test_hand_over_is_recorded_in_every_mode_but_off_and_stays_findable_for_the_assist(
    submit, make_opener, add_assist_job, job_store, mode
):
    """Checks that a dry run hands over too, and that the assist command still finds the handed-over job."""
    # given
    job = add_assist_job()

    # when
    [application] = submit(opener=make_opener(), mode=mode)

    # then
    assert application.reason == submit_command.CAPTCHA_REASON
    assert [item.key for item in submit_command.assist_jobs(job_store=job_store)] == [job.key]


def test_hand_over_is_not_recorded_when_submitting_is_off(submit, make_opener, add_assist_job, job_store):
    """Checks that off means nothing happens, not even a hand-over."""
    # given
    add_assist_job()

    # when
    results = submit(opener=make_opener(), mode=models.SubmitMode.OFF)

    # then
    assert (results, _statuses(job_store)) == ([], [models.JobStatus.PREPARED])


def test_hand_over_waits_while_the_company_is_in_cooldown(submit, make_opener, add_assist_job, job_store):
    """Checks that a company with a sent application gets no hand-over, so the cooldown holds."""
    # given
    add_assist_job(company='Globex')
    _sent_application(
        job_store,
        company='globex',
        attempted_at=datetime.datetime.now(tz=datetime.timezone.utc),
        job_key='ashby:Other:9',
    )

    # when
    results = submit(opener=make_opener(), mode=models.SubmitMode.AUTO)

    # then
    assert (results, _statuses(job_store)) == ([], [models.JobStatus.PREPARED])


def test_hand_over_waits_when_the_vacancy_already_has_an_application(submit, make_opener, add_assist_job, job_store):
    """Checks that a vacancy that was already sent under another job is not handed to the person again."""
    # given
    add_assist_job(company='Globex', external_id='1')
    _sent_application(
        job_store,
        company='Other',
        attempted_at=datetime.datetime.now(tz=datetime.timezone.utc),
        job_key='ashby:Other:9',
        apply_url='https://jobs.ashbyhq.com/globex/1',
    )

    # when
    results = submit(opener=make_opener(), mode=models.SubmitMode.AUTO)

    # then
    assert results == []


def test_hand_over_ignores_the_daily_cap_and_the_form_cap(submit, make_opener, add_assist_job, monkeypatch):
    """Checks that nothing is sent for a hand-over, so the caps for sent forms do not apply."""
    # given
    monkeypatch.setattr(settings, 'MAX_APPLICATIONS_PER_DAY', 0)
    add_assist_job(external_id='1', company='Globex')
    add_assist_job(external_id='2', company='Initech')

    # when
    results = submit(opener=make_opener(), mode=models.SubmitMode.AUTO, max_forms=0)

    # then
    assert [item.company for item in results] == ['Globex', 'Initech']


@pytest.mark.parametrize('mode', [models.SubmitMode.DRY_RUN, models.SubmitMode.AUTO])
def test_hand_over_puts_the_company_in_cooldown_in_every_mode(
    submit, make_opener, add_assist_job, add_prepared_job, mode
):
    """Checks that the person is expected to send it, so no other job of that company is handled meanwhile."""
    # given
    add_assist_job(external_id='1', company='Globex')
    submit(opener=make_opener(), mode=mode)
    add_prepared_job(external_id='2', company='Globex')
    opener = make_opener()

    # when
    results = submit(opener=opener, mode=mode)

    # then
    assert (results, opener.urls) == ([], [])


def test_hand_over_does_not_count_for_the_daily_cap_or_the_vacancy_dedupe(
    submit, make_opener, add_assist_job, job_store, monkeypatch
):
    """Checks that a hand-over sent nothing, so it only holds the company cooldown and nothing else."""
    # given
    monkeypatch.setattr(settings, 'MAX_APPLICATIONS_PER_DAY', 1)
    job = add_assist_job(external_id='1', company='Globex')
    submit(opener=make_opener(), mode=models.SubmitMode.AUTO)
    now = datetime.datetime.now(tz=datetime.timezone.utc)
    [handed_over] = job_store.applications()

    # then
    assert submit_command.daily_cap_reached(sent_applications=[handed_over], now=now) is False
    assert submit_command.vacancy_already_applied(job=job, applications=[handed_over]) is False
    other_job_with_same_link = models.Job(
        source=job.source, company='Globex', external_id='2', title='Other', location='Berlin', description='',
        apply_url=job.apply_url,
    )
    assert submit_command.vacancy_already_applied(job=other_job_with_same_link, applications=[handed_over]) is False


def test_failed_captcha_attempt_does_not_put_the_company_in_cooldown(job_store):
    """Checks that a captcha that stopped a real attempt keeps today's rule: nothing was sent, so no cooldown."""
    # given
    now = datetime.datetime.now(tz=datetime.timezone.utc)
    _sent_application(
        job_store,
        company='Globex',
        attempted_at=now,
        job_key='ashby:Globex:1',
        status=models.ApplicationStatus.FAILED,
    )
    [failed] = job_store.applications()
    failed.reason = submit_command.CAPTCHA_REASON

    # when
    cooled = submit_command.companies_in_cooldown(
        applications=[failed], now=now, statuses=submit_command.cooldown_statuses(mode=models.SubmitMode.AUTO)
    )

    # then
    assert cooled == set()


def test_assist_still_opens_a_job_that_the_server_handed_over(submit, make_opener, add_assist_job):
    """Checks that the hand-over does not put its own company in cooldown for the assist command."""
    # given
    add_assist_job(company='Globex')
    submit(opener=make_opener(), mode=models.SubmitMode.AUTO)
    opener = make_opener()

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.AUTO, assisted=True)

    # then
    assert application.status == models.ApplicationStatus.SENT


def test_source_listed_in_the_auto_sources_setting_is_opened(
    submit, make_opener, add_prepared_job, monkeypatch
):
    """Checks that the set of auto sources is a setting, so a source without a captcha can be added."""
    # given
    monkeypatch.setattr(settings, 'AUTO_SUBMIT_SOURCES', ['greenhouse', 'ashby'])
    add_prepared_job(source=models.SourceKind.ASHBY, apply_url='https://jobs.ashbyhq.com/acme/abc')
    opener = make_opener()

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.AUTO)

    # then
    assert (application.status, opener.urls) == (models.ApplicationStatus.SENT, ['https://jobs.ashbyhq.com/acme/abc/application'])


def test_assist_jobs_are_prepared_non_auto_jobs_and_form_jobs_stopped_by_a_captcha(add_prepared_job, job_store):
    """Checks which jobs the assist takes: not the jobs that the server sends, not jobs without a form."""
    # given
    add_prepared_job(external_id='1', company='Acme')
    ashby = add_prepared_job(
        external_id='2', company='Globex', source=models.SourceKind.ASHBY, apply_url='https://jobs.ashbyhq.com/globex/2'
    )
    captcha = add_prepared_job(external_id='3', company='Initech')
    job_store.mark_manual(job=captcha, reason='captcha')
    other_reason = add_prepared_job(external_id='4', company='Umbrella')
    job_store.mark_manual(job=other_reason, reason='no answer for: Why us?')
    add_prepared_job(
        external_id='5', company='Hooli', source=models.SourceKind.ARBEITNOW, apply_url='https://www.arbeitnow.com/jobs/5'
    )

    # when
    jobs = submit_command.assist_jobs(job_store=job_store)

    # then
    assert [job.key for job in jobs] == [ashby.key, captcha.key]


def test_submit_stage_of_a_run_lists_an_old_prepared_captcha_job_as_a_hand_over_and_not_as_a_failure(
    make_opener, add_prepared_job, job_store, make_fake_form_llm, make_profile, monkeypatch
):
    """Checks that a prepared job of a captcha source, left from an older run, is reported as a hand-over, apart from the manual queue."""
    # given
    monkeypatch.setattr(settings, 'SUBMIT_MODE', models.SubmitMode.DRY_RUN)
    add_prepared_job(
        company='Globex', source=models.SourceKind.ASHBY, apply_url='https://jobs.ashbyhq.com/globex/abc'
    )
    summary = run_command.RunSummary()

    # when
    run_command.submit_jobs(
        profile=make_profile(),
        cv_text='# Jane Doe',
        answers_text='',
        form_answers_text='',
        job_store=job_store,
        llm_client=make_fake_form_llm(actions=FILL_ALL),
        form_opener=make_opener(),
        summary=summary,
        deadline=run_deadline.RunDeadline(seconds=3600),
    )

    # then
    assert ([item.company for item in summary.hand_overs], summary.manual) == (['Globex'], [])


@pytest.fixture
def add_assist_job(add_prepared_job):
    def _add_assist_job(external_id: str = '1', company: str = 'Globex') -> models.Job:
        return add_prepared_job(
            external_id=external_id,
            company=company,
            source=models.SourceKind.ASHBY,
            apply_url=f'https://jobs.ashbyhq.com/{company.lower()}/{external_id}',
        )

    return _add_assist_job


def test_assist_leaves_out_a_captcha_job_without_its_files(add_prepared_job, job_store):
    """Checks that a job handed over before preparing is not opened by the assist: the form step needs its letter."""
    # given
    with_files = add_prepared_job(external_id='1', company='Initech')
    job_store.mark_manual(job=with_files, reason=submit_command.CAPTCHA_REASON)
    without_files = add_prepared_job(external_id='2', company='Hooli')
    job_store.mark_manual(job=without_files, reason=submit_command.CAPTCHA_REASON)
    (applications.files_dir(job_key=without_files.key) / applications.COVER_LETTER_NAME).unlink()

    # when
    jobs = submit_command.assist_jobs(job_store=job_store)

    # then
    assert [job.key for job in jobs] == [with_files.key]


def test_assist_opens_only_jobs_that_need_a_person(
    submit, make_opener, add_prepared_job, add_assist_job, job_store
):
    """Checks that the assist takes Ashby, Lever and captcha jobs, and leaves the jobs that the server sends."""
    # given
    add_prepared_job(external_id='1', company='Acme')
    ashby = add_assist_job(external_id='2', company='Globex')
    captcha = add_prepared_job(external_id='3', company='Initech')
    job_store.mark_manual(job=captcha, reason='captcha')
    opener = make_opener()

    # when
    results = submit(opener=opener, mode=models.SubmitMode.AUTO, assisted=True)

    # then
    assert sorted(application.job_key for application in results) == sorted([ashby.key, captcha.key])
    assert opener.urls == ['https://jobs.ashbyhq.com/globex/2/application', 'https://boards.greenhouse.io/initech/jobs/3']


def test_assist_does_not_stop_at_a_captcha_and_waits_for_the_person(
    submit, make_opener, add_assist_job, job_store
):
    """Checks that a visible captcha is left for the person: the click is made, with the long wait, and a hint is shown."""
    # given
    add_assist_job()
    opener = make_opener(captcha_before=True)
    shown = []

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.AUTO, assisted=True, announce=shown.append)

    # then
    assert application.status == models.ApplicationStatus.SENT
    assert opener.session.assisted_submits == [True]
    assert submit_command.ASSIST_SOLVE_CAPTCHA_MESSAGE in shown
    assert _statuses(job_store) == [models.JobStatus.SENT]


def test_server_stage_still_stops_at_a_captcha_and_does_not_use_the_long_wait(
    submit, make_opener, add_prepared_job
):
    """Checks that the assisted wait is not used by the server stage, where nobody can solve the captcha."""
    # given
    add_prepared_job()
    opener = make_opener()

    # when
    submit(opener=opener, mode=models.SubmitMode.AUTO)

    # then
    assert opener.session.assisted_submits == [False]


@pytest.mark.parametrize(
    'outcome', [form_browser.SubmitOutcome.NO_CONFIRMATION, form_browser.SubmitOutcome.INVALID]
)
def test_assist_wait_without_confirmation_is_failed_and_the_job_stays_prepared(
    submit, make_opener, add_assist_job, job_store, outcome
):
    """Checks that a window left unsolved is never recorded as sent, nor as a possible send."""
    # given
    add_assist_job()
    opener = make_opener(outcome=outcome)

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.AUTO, assisted=True)

    # then
    assert application.status == models.ApplicationStatus.FAILED
    assert _statuses(job_store) == [models.JobStatus.PREPARED]
    assert submit_command.daily_cap_reached(sent_applications=[application], now=application.attempted_at) is False


def test_assist_window_closed_during_the_wait_is_failed_and_the_job_stays_prepared(
    submit, make_opener, add_assist_job, job_store
):
    """Checks that closing the window, which ends the wait with a browser error, leaves the job queued and not unconfirmed."""
    # given
    add_assist_job()
    opener = make_opener()
    opener.session.submit_error = form_browser.FormError('cannot wait for the result: TargetClosedError')

    # when
    [application] = submit(opener=opener, mode=models.SubmitMode.AUTO, assisted=True)

    # then
    assert (application.status, application.reason) == (
        models.ApplicationStatus.FAILED,
        'cannot wait for the result: TargetClosedError',
    )
    assert _statuses(job_store) == [models.JobStatus.PREPARED]


def test_assist_opens_one_form_per_company_and_stops_at_the_form_limit(
    submit, make_opener, add_assist_job
):
    """Checks that the assist keeps the one-per-company rule and the cap of forms of the run."""
    # given
    add_assist_job(external_id='1', company='Globex')
    add_assist_job(external_id='2', company='Globex')
    add_assist_job(external_id='3', company='Initech')
    add_assist_job(external_id='4', company='Umbrella')
    opener = make_opener()

    # when
    results = submit(opener=opener, mode=models.SubmitMode.AUTO, assisted=True, max_forms=2)

    # then
    assert [application.company for application in results] == ['Globex', 'Initech']


def test_assist_respects_the_daily_cap_and_the_company_cooldown(
    submit, make_opener, add_assist_job, job_store, monkeypatch
):
    """Checks that the limits of the server apply to the assist too, with the applications recorded so far."""
    # given
    sent_job = add_assist_job(external_id='1', company='Globex')
    add_assist_job(external_id='2', company='Globex')
    add_assist_job(external_id='3', company='Initech')
    job_store.save_application(
        application=models.Application(
            job_key='ashby:Other:9',
            company='Globex',
            title='Engineer',
            source=models.SourceKind.ASHBY,
            apply_url='https://jobs.ashbyhq.com/other/9',
            mode=models.ApplicationMode.AUTO,
            status=models.ApplicationStatus.SENT,
            attempted_at=datetime.datetime.now(tz=datetime.timezone.utc),
        )
    )
    opener = make_opener()

    # when
    cooled = submit(opener=opener, mode=models.SubmitMode.AUTO, assisted=True)
    monkeypatch.setattr(settings, 'MAX_APPLICATIONS_PER_DAY', 1)
    capped = submit(opener=make_opener(), mode=models.SubmitMode.AUTO, assisted=True)

    # then
    assert [application.company for application in cooled] == ['Initech']
    assert capped == []
    assert sent_job.key not in [application.job_key for application in cooled]


def test_assist_does_not_apply_twice_for_the_same_vacancy(submit, make_opener, add_assist_job, add_prepared_job, job_store):
    """Checks the vacancy rule: a vacancy that another job already sent is not opened again."""
    # given
    add_assist_job(external_id='1', company='Globex')
    other = add_prepared_job(
        external_id='1', company='Globex Inc', source=models.SourceKind.ASHBY, apply_url='https://jobs.ashbyhq.com/globex/1'
    )
    job_store.mark_sent(job=other)
    job_store.save_application(
        application=models.Application(
            job_key=other.key,
            company=other.company,
            title=other.title,
            source=other.source,
            apply_url=other.apply_url,
            mode=models.ApplicationMode.AUTO,
            status=models.ApplicationStatus.SENT,
            attempted_at=datetime.datetime.now(tz=datetime.timezone.utc) - datetime.timedelta(days=60),
        )
    )
    opener = make_opener()

    # when
    results = submit(opener=opener, mode=models.SubmitMode.AUTO, assisted=True)

    # then
    assert (results, opener.urls) == ([], [])


def test_saved_plan_is_used_with_no_llm_call_and_no_fact_check(submit, make_opener, add_prepared_job, make_fake_form_llm):
    """Checks that a plan saved at night is filled as it is, because it was checked when it was made."""
    # given
    job = add_prepared_job()
    saved_plan = form_mapper.FormPlan(
        actions=[
            form_mapper.FormAction(field_id='f0', action=form_mapper.FieldAction.FILL, value='Saved Jane'),
            form_mapper.FormAction(field_id='f1', action=form_mapper.FieldAction.UPLOAD_CV),
        ],
        unanswerable_required=[],
    )
    applications.save_form_plan(job_dir=applications.files_dir(job_key=job.key), plan=saved_plan)
    opener = make_opener()
    fake_llm = make_fake_form_llm()

    # when
    submit(opener=opener, mode=models.SubmitMode.DRY_RUN, fake_llm=fake_llm)

    # then
    assert (fake_llm.prompts, fake_llm.claim_prompts) == ([], [])
    [(filled_plan, _, _)] = opener.session.fill_calls
    assert filled_plan == saved_plan


def test_saved_plan_with_a_field_that_is_not_in_the_form_is_ignored_and_the_form_is_planned_again(
    submit, make_opener, add_prepared_job, make_fake_form_llm
):
    """Checks that a form that changed since the night is planned with the LLM, not filled from an outdated plan."""
    # given
    job = add_prepared_job()
    outdated_plan = form_mapper.FormPlan(
        actions=[form_mapper.FormAction(field_id='f9', action=form_mapper.FieldAction.FILL, value='Old')],
        unanswerable_required=[],
    )
    applications.save_form_plan(job_dir=applications.files_dir(job_key=job.key), plan=outdated_plan)
    opener = make_opener()
    fake_llm = make_fake_form_llm(actions=FILL_ALL)

    # when
    submit(opener=opener, mode=models.SubmitMode.DRY_RUN, fake_llm=fake_llm)

    # then
    assert len(fake_llm.prompts) == 1
    [(filled_plan, _, _)] = opener.session.fill_calls
    assert [action.field_id for action in filled_plan.actions] == ['f0', 'f1']


def test_answers_file_lists_each_planned_field_by_its_label_with_the_file_name_for_uploads(
    submit, make_opener, add_prepared_job
):
    """Checks the readable copy of the plan that goes to the person: label and value, and a file name for an upload."""
    # given
    job = add_prepared_job()

    # when
    submit(opener=make_opener(), mode=models.SubmitMode.DRY_RUN)

    # then
    answers = (applications.files_dir(job_key=job.key) / applications.FORM_ANSWERS_NAME).read_text(encoding='utf-8')
    assert answers == 'First name: Jane\nResume: cv.pdf\n'


def test_answers_and_fields_files_are_written_when_the_plan_is_made_at_night_but_not_for_a_rejected_plan(
    job_store, add_prepared_job, make_opener, make_fake_form_llm, make_profile
):
    """Checks that the night planning writes the answers and the field labels, and a form that cannot be planned leaves none."""
    # given
    planned_job = add_prepared_job(external_id='1', company='Acme')
    rejected_job = add_prepared_job(external_id='2', company='Globex')

    def make_submitter(fake_llm):
        return submit_command.Submitter(
            profile=make_profile(),
            cv_text='# Jane Doe',
            answers_text='',
            form_answers_text='first_name: Jane',
            job_store=job_store,
            llm_client=fake_llm,
            opener=make_opener(),
            mode=models.SubmitMode.DRY_RUN,
            deadline=run_deadline.RunDeadline(seconds=3600),
        )

    # when
    make_submitter(make_fake_form_llm(actions=FILL_ALL)).plan_for_phone(job=planned_job)
    make_submitter(make_fake_form_llm(actions=FILL_ALL, unanswerable_required=['Visa'])).plan_for_phone(job=rejected_job)

    # then
    assert (applications.files_dir(job_key=planned_job.key) / applications.FORM_ANSWERS_NAME).is_file()
    assert not (applications.files_dir(job_key=rejected_job.key) / applications.FORM_ANSWERS_NAME).exists()
    assert (applications.files_dir(job_key=planned_job.key) / applications.FORM_FIELDS_NAME).is_file()
    assert not (applications.files_dir(job_key=rejected_job.key) / applications.FORM_FIELDS_NAME).exists()
