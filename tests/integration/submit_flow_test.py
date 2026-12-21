import contextlib
import pathlib

import pytest

from job_autoapply import applications, browser, form_browser, models, run_deadline, settings, store, submit_command

pytestmark = pytest.mark.chromium

FORM_ANSWERS = 'first_name: Jane\nlast_name: Doe\nemail: jane@example.com\n'
GREENHOUSE_ACTIONS = [
    {'field_id': 'f0', 'action': 'fill', 'value': 'Jane'},
    {'field_id': 'f1', 'action': 'fill', 'value': 'Doe'},
    {'field_id': 'f2', 'action': 'fill', 'value': 'jane@example.com'},
    {'field_id': 'f4', 'action': 'upload_cv', 'value': ''},
    {'field_id': 'f7', 'action': 'select', 'value': 'Yes'},
]


class FakeLlm:
    def __init__(self, actions: list[dict]):
        self._actions = actions

    def ask_json(self, prompt: str, schema: dict) -> dict:
        if 'unsupported_claims' in schema['properties']:
            return {'unsupported_claims': []}
        return {'actions': self._actions, 'unanswerable_required': []}


class LocalFormOpener:
    """Open the local test form instead of the real form link; the real link is remembered."""

    def __init__(self, opener: form_browser.ChromiumFormOpener, local_url: str):
        self._opener = opener
        self._local_url = local_url
        self.urls: list[str] = []

    def open_form(self, url: str) -> contextlib.AbstractContextManager[form_browser.FormSession]:
        self.urls.append(url)
        return self._opener.open_form(url=self._local_url)


@pytest.fixture
def run_submitter(form_server, tmp_path, monkeypatch, make_profile):
    monkeypatch.setattr(settings, 'DATA_DIR', tmp_path / 'data')
    job_store = store.JobStore(path=tmp_path / 'state.sqlite3')
    lazy_browser = browser.LazyBrowser()

    def _run_submitter(
        form_name: str, mode: models.SubmitMode, actions: list[dict], code_source=None, assisted: bool = False
    ):
        job = models.Job(
            source=models.SourceKind.ASHBY if assisted else models.SourceKind.GREENHOUSE,
            company='Acme',
            external_id='1',
            title='Engineer',
            location='Berlin, Germany',
            description='text',
            apply_url='https://jobs.ashbyhq.com/acme/1' if assisted else 'https://boards.greenhouse.io/acme/jobs/1',
        )
        job_store.add(jobs=[job])
        job_store.mark_scored(job=job, score=80, reason='ok')
        files_dir = applications.files_dir(job_key=job.key)
        files_dir.mkdir(parents=True)
        (files_dir / applications.COVER_LETTER_NAME).write_text('Dear team', encoding='utf-8')
        (files_dir / applications.CV_PDF_NAME).write_bytes(b'%PDF cv')
        job_store.mark_prepared(job=job, files_dir=files_dir)
        opener = LocalFormOpener(
            opener=form_browser.ChromiumFormOpener(browser=lazy_browser, is_form_host=lambda hostname: True),
            local_url=form_server.url(form_name),
        )
        submitter = submit_command.Submitter(
            profile=make_profile(locations=[models.Location(country='Germany')]),
            cv_text='# Jane Doe',
            answers_text='',
            form_answers_text=FORM_ANSWERS,
            job_store=job_store,
            llm_client=FakeLlm(actions=actions),
            opener=opener,
            mode=mode,
            deadline=run_deadline.RunDeadline(seconds=3600),
            code_source=code_source,
            assisted=assisted,
        )
        return submitter.run(), opener, files_dir

    yield _run_submitter
    lazy_browser.close()
    job_store.close()


def test_dry_run_fills_a_real_form_and_never_clicks_submit(run_submitter, form_server):
    """Checks the dry run in a real browser: a screenshot is saved and nothing reaches the server."""
    # when
    [application], opener, files_dir = run_submitter('greenhouse_like.html', models.SubmitMode.DRY_RUN, GREENHOUSE_ACTIONS)

    # then
    assert application.status == models.ApplicationStatus.FILLED
    assert opener.urls == ['https://boards.greenhouse.io/acme/jobs/1']
    assert (files_dir / 'form.png').read_bytes().startswith(b'\x89PNG')
    assert form_server.posts == []


def test_auto_mode_clicks_submit_uploads_the_cv_and_detects_the_thank_you_page(run_submitter, form_server):
    """Checks the auto path in a real browser: the post has the answers and the CV, and the success text is found."""
    # when
    [application], _, files_dir = run_submitter('greenhouse_like.html', models.SubmitMode.AUTO, GREENHOUSE_ACTIONS)

    # then
    assert application.status == models.ApplicationStatus.SENT
    [body] = form_server.posts
    assert b'jane@example.com' in body
    assert b'%PDF cv' in body
    assert (files_dir / 'submitted.png').exists()


def test_form_with_a_captcha_frame_goes_to_the_manual_queue_and_is_not_posted(run_submitter, form_server):
    """Checks that a visible captcha stops an auto application before the click."""
    # when
    [application], _, _ = run_submitter('captcha.html', models.SubmitMode.AUTO, GREENHOUSE_ACTIONS)

    # then
    assert (application.status, application.reason) == (models.ApplicationStatus.MANUAL, 'captcha')
    assert form_server.posts == []


def test_form_with_a_required_question_without_an_answer_goes_to_the_manual_queue(run_submitter, form_server):
    """Checks that an unknown required question stops the job and names the question."""
    # given
    actions = [{'field_id': 'f0', 'action': 'fill', 'value': 'Jane'}]

    # when
    [application], _, _ = run_submitter('required_question.html', models.SubmitMode.AUTO, actions)

    # then
    assert (application.status, application.reason) == (
        models.ApplicationStatus.MANUAL,
        'no answer for: Which visa do you hold? *',
    )
    assert form_server.posts == []


@pytest.mark.parametrize(
    ('form_name', 'expected_reason'),
    [
        ('invalid_after_submit.html', 'the form needs corrections'),
        ('captcha_after_submit.html', 'captcha'),
        ('turnstile_closed_shadow_after_submit.html', 'captcha'),
    ],
)
def test_refused_form_and_captcha_after_the_click_are_failed_and_do_not_count_for_the_limits(
    run_submitter, form_name, expected_reason
):
    """Checks the whole auto path: nothing that the site refused is recorded as sent or unconfirmed."""
    # given
    actions = [
        {'field_id': 'f0', 'action': 'upload_cv', 'value': ''},
        {'field_id': 'f1', 'action': 'fill', 'value': 'Jane'},
    ]

    # when
    [application], _, _ = run_submitter(form_name, models.SubmitMode.AUTO, actions)

    # then
    assert (application.status, application.reason) == (models.ApplicationStatus.FAILED, expected_reason)
    assert submit_command.daily_cap_reached(sent_applications=[application], now=application.attempted_at) is False


class FakeCodeSource:
    def __init__(self, code: str | None):
        self._code = code

    def wait_for_code(self, since) -> str | None:
        return self._code


CODE_FORM_ACTIONS = [
    {'field_id': 'f0', 'action': 'upload_cv', 'value': ''},
    {'field_id': 'f1', 'action': 'fill', 'value': 'Jane'},
]


@pytest.mark.parametrize(
    'form_name', ['email_code_step.html', 'email_code_step_single_input.html', 'email_code_step_french.html']
)
def test_code_step_after_the_first_click_is_answered_with_the_mailed_code_and_the_second_click_is_sent(
    run_submitter, form_name
):
    """Checks the whole path in a real browser: the code goes into the boxes, one character each or all in one.

    The step is found also when the page is not in English."""
    # when
    [application], _, _ = run_submitter(
        form_name, models.SubmitMode.AUTO, CODE_FORM_ACTIONS, code_source=FakeCodeSource(code='Ab3dE9fG')
    )

    # then
    assert (application.status, application.reason) == (models.ApplicationStatus.SENT, None)


def test_wrong_code_in_a_real_form_is_failed_and_not_sent(run_submitter):
    """Checks that a refused code is read as a refusal, not as a send."""
    # when
    [application], _, _ = run_submitter(
        'email_code_step.html', models.SubmitMode.AUTO, CODE_FORM_ACTIONS, code_source=FakeCodeSource(code='Wrong123')
    )

    # then
    assert (application.status, application.reason) == (models.ApplicationStatus.FAILED, 'the form needs corrections')


def test_code_step_without_a_code_source_is_failed_and_does_not_count_for_the_limits(run_submitter):
    """Checks that the step is recognised after the click and nothing is typed or sent when the feature is off."""
    # when
    [application], _, _ = run_submitter('email_code_step.html', models.SubmitMode.AUTO, CODE_FORM_ACTIONS)

    # then
    assert (application.status, application.reason) == (models.ApplicationStatus.FAILED, 'e-mail code needed')
    assert submit_command.daily_cap_reached(sent_applications=[application], now=application.attempted_at) is False


def test_assisted_apply_waits_while_the_person_solves_the_captcha_and_reads_the_confirmation(
    run_submitter, form_server, monkeypatch
):
    """Checks in a real browser that a visible captcha is not a result in assisted mode; the wait ends at the confirmation."""
    # given
    monkeypatch.setattr(settings, 'ASSIST_WAIT_SECONDS', 20)

    # when
    [application], _, _ = run_submitter(
        'captcha_solved_by_person.html', models.SubmitMode.AUTO, CODE_FORM_ACTIONS, assisted=True
    )

    # then
    assert (application.status, application.reason) == (models.ApplicationStatus.SENT, None)


def test_assisted_apply_without_a_confirmation_in_time_is_failed_and_not_sent(run_submitter, monkeypatch):
    """Checks that a captcha left unsolved ends at the wait time as not sent, never as unconfirmed."""
    # given
    monkeypatch.setattr(settings, 'ASSIST_WAIT_SECONDS', 2)

    # when
    [application], _, _ = run_submitter('captcha_after_submit.html', models.SubmitMode.AUTO, CODE_FORM_ACTIONS, assisted=True)

    # then
    assert (application.status, application.reason) == (models.ApplicationStatus.FAILED, 'no confirmation in the browser window')
    assert submit_command.daily_cap_reached(sent_applications=[application], now=application.attempted_at) is False


def test_assisted_apply_waits_while_the_person_types_the_mailed_code(run_submitter, form_server, monkeypatch):
    """Checks that the code step is no result in assisted mode, so the person can type the code from the mail."""
    # given
    monkeypatch.setattr(settings, 'ASSIST_WAIT_SECONDS', 20)

    # when
    [application], _, _ = run_submitter(
        'email_code_typed_by_person.html', models.SubmitMode.AUTO, CODE_FORM_ACTIONS, assisted=True
    )

    # then
    assert (application.status, application.reason) == (models.ApplicationStatus.SENT, None)
