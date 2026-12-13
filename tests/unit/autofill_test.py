import base64
import datetime
import http.server
import json
import threading

import attr
import httpx
import pytest

from job_autoapply import applications, autofill, form_mapper, form_reader, models, phone_link, phone_server, settings, store, submit_command

PREFIX = '/apply'
JOB = models.Job(
    source=models.SourceKind.ASHBY,
    company='Globex',
    external_id='1',
    title='Engineer',
    location='Berlin',
    description='text',
    apply_url='https://jobs.ashbyhq.com/globex/1',
)
OTHER_JOB = models.Job(
    source=models.SourceKind.ASHBY,
    company='Initech',
    external_id='2',
    title='Engineer',
    location='Berlin',
    description='text',
    apply_url='https://jobs.ashbyhq.com/initech/2',
)
FIELDS = [
    form_reader.FormField(field_id='f0', label='Full name *', kind=form_reader.FieldKind.TEXT, required=True),
    form_reader.FormField(field_id='f1', label='Resume', kind=form_reader.FieldKind.FILE, required=False),
    form_reader.FormField(field_id='f2', label='Notes', kind=form_reader.FieldKind.TEXTAREA, required=False),
]
PLAN = form_mapper.FormPlan(
    actions=[
        form_mapper.FormAction(field_id='f0', action=form_mapper.FieldAction.FILL, value='Jane Doe'),
        form_mapper.FormAction(field_id='f1', action=form_mapper.FieldAction.UPLOAD_CV),
    ],
    unanswerable_required=[],
)


class FakeNotifier:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def __call__(self, text: str) -> None:
        self.messages.append(text)


@pytest.fixture
def notifier() -> FakeNotifier:
    return FakeNotifier()


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'DATA_DIR', tmp_path)
    monkeypatch.setattr(settings, 'DB_PATH', tmp_path / 'state.sqlite3')
    monkeypatch.setattr(settings, 'PHONE_ASSIST_BASE_URL', f'https://example.org{PREFIX}')
    monkeypatch.setattr(settings, 'PHONE_ASSIST_SECRET', 'top-secret')
    return tmp_path


def _hand_over(job: models.Job, with_files: bool = True) -> None:
    """Put a job in the state that the night run leaves: handed over for a captcha, with its files and plan."""
    job_store = store.JobStore(path=settings.DB_PATH)
    job_store.add([job])
    submit_command.hand_over_job(job=job, job_store=job_store, mode=models.SubmitMode.AUTO)
    job_store.close()
    if with_files:
        job_dir = applications.files_dir(job_key=job.key)
        job_dir.mkdir(parents=True)
        (job_dir / applications.COVER_LETTER_NAME).write_text('letter', encoding='utf-8')
        (job_dir / applications.CV_PDF_NAME).write_bytes(b'%PDF cv')
        (job_dir / applications.COVER_LETTER_PDF_NAME).write_bytes(b'%PDF letter')
        applications.save_form_plan(job_dir=job_dir, plan=PLAN)
        applications.save_form_fields(job_dir=job_dir, fields=FIELDS)


@pytest.fixture
def server(data_dir, notifier):
    autofill_service = autofill.Autofill(
        open_store=lambda: store.JobStore(path=settings.DB_PATH), waiting_jobs=phone_server.list_assist_jobs, notify=notifier
    )
    handler = phone_server.make_handler(autofill_service=autofill_service, prefix=PREFIX)
    httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f'http://127.0.0.1:{httpd.server_port}'
    httpd.shutdown()
    httpd.server_close()


def _link_path(job: models.Job) -> str:
    return phone_link.link_for(job_key=job.key).removeprefix('https://example.org')


def _sent_applications() -> list[models.Application]:
    job_store = store.JobStore(path=settings.DB_PATH)
    try:
        return [item for item in job_store.applications() if item.status == models.ApplicationStatus.SENT]
    finally:
        job_store.close()


def test_fill_data_has_only_the_planned_actions_with_labels_and_both_files(server):
    """Checks what the extension gets: the actions with the label of their field, and the files as base64."""
    # given
    _hand_over(JOB)

    # when
    response = httpx.get(f'{server}{_link_path(JOB)}/fill.json')

    # then
    assert response.status_code == 200
    assert response.json() == {
        'actions': [
            {'field_id': 'f0', 'label': 'Full name *', 'action': 'fill', 'value': 'Jane Doe'},
            {'field_id': 'f1', 'label': 'Resume', 'action': 'upload_cv', 'value': ''},
        ],
        'files': {
            'cv': {'name': 'cv.pdf', 'base64': base64.b64encode(b'%PDF cv').decode('ascii')},
            'cover_letter': {'name': 'cover_letter.pdf', 'base64': base64.b64encode(b'%PDF letter').decode('ascii')},
        },
        'submit': False,
    }


@pytest.mark.parametrize('enabled', [True, False])
def test_fill_data_carries_the_submit_switch_of_the_setting(server, monkeypatch, enabled):
    """Checks that the server decides whether the extension presses Submit, so the person can turn it off."""
    # given
    _hand_over(JOB)
    monkeypatch.setattr(settings, 'AUTOFILL_SUBMIT_ENABLED', enabled)

    # when
    response = httpx.get(f'{server}{_link_path(JOB)}/fill.json')

    # then
    assert response.json()['submit'] is enabled


def test_waiting_forms_keep_captcha_jobs_with_all_their_data_and_put_the_best_score_first(data_dir, notifier):
    """Checks the open-all list: no job without data or from a site with no captcha, best score first, no score last."""
    # given
    low = attr.evolve(JOB, external_id='low', company='Low', score=60)
    high = attr.evolve(JOB, external_id='high', company='High', score=90)
    unscored = attr.evolve(JOB, external_id='unscored', company='Unscored', score=None)
    no_files = attr.evolve(JOB, external_id='no-files', company='NoFiles', score=99)
    other_source = attr.evolve(JOB, source=models.SourceKind.GREENHOUSE, external_id='gh', company='Plain', score=95)
    jobs = [low, unscored, high, no_files, other_source]
    for job in jobs:
        _hand_over(job, with_files=job is not no_files)
    service = autofill.Autofill(open_store=lambda: None, waiting_jobs=lambda: jobs, notify=notifier)

    # when
    forms = service.waiting_forms()

    # then
    assert [form.company for form in forms] == ['High', 'Low', 'Unscored']
    assert (forms[0].job_url, forms[0].signed_link) == (high.apply_url, phone_link.link_for(job_key=high.key))


def test_fill_data_leaves_out_skipped_fields(server):
    """Checks that a skip action is not sent, because it asks the extension to do nothing."""
    # given
    _hand_over(JOB)
    skipping_plan = form_mapper.FormPlan(
        actions=[*PLAN.actions, form_mapper.FormAction(field_id='f2', action=form_mapper.FieldAction.SKIP)],
        unanswerable_required=[],
    )
    applications.save_form_plan(job_dir=applications.files_dir(job_key=JOB.key), plan=skipping_plan)

    # when
    labels = [action['label'] for action in httpx.get(f'{server}{_link_path(JOB)}/fill.json').json()['actions']]

    # then
    assert labels == ['Full name *', 'Resume']


@pytest.mark.parametrize('problem', ['bad signature', 'unknown job', 'no files', 'no saved fields'])
def test_fill_data_is_not_found_for_a_bad_link_or_a_job_that_is_not_ready(server, problem):
    """Checks that nothing leaks for a link that was not made by us, or a job with no plan or files."""
    # given
    _hand_over(JOB, with_files=problem != 'no files')
    path = _link_path(JOB)
    if problem == 'bad signature':
        path = path[:-4] + '0000'
    elif problem == 'unknown job':
        path = _link_path(OTHER_JOB)
    elif problem == 'no saved fields':
        (applications.files_dir(job_key=JOB.key) / applications.FORM_FIELDS_NAME).unlink()

    # when
    response = httpx.get(f'{server}{path}/fill.json')

    # then
    assert response.status_code == 404


def test_start_link_sends_the_person_to_the_form_with_the_fill_data_address(server):
    """Checks that the report link opens the form page itself, as the job page of a career site may have no form."""
    # given
    _hand_over(JOB)

    # when
    response = httpx.get(f'{server}{_link_path(JOB)}/go')

    # then
    fill_address = f'{phone_link.link_for(job_key=JOB.key)}/fill.json'
    assert response.status_code == 303
    assert response.headers['location'] == f'https://jobs.ashbyhq.com/globex/1/application#autoapply={fill_address}'


@pytest.mark.parametrize('problem', ['bad signature', 'job already sent'])
def test_start_link_of_a_bad_link_or_a_job_that_is_not_waiting_is_not_found(server, problem):
    """Checks that an old report link does not open a form that was already sent."""
    # given
    _hand_over(JOB)
    path = _link_path(JOB)
    if problem == 'bad signature':
        path = path[:-4] + '0000'
    else:
        httpx.post(f'{server}{path}/sent')

    # when
    response = httpx.get(f'{server}{path}/go')

    # then
    assert response.status_code == 404


def test_sent_is_recorded_as_a_sent_application_and_the_files_are_deleted_and_telegram_told(server, notifier):
    """Checks the whole result of a sent form: the record, the job state, the deleted files and the one message."""
    # given
    _hand_over(JOB)

    # when
    response = httpx.post(f'{server}{_link_path(JOB)}/sent')

    # then
    assert response.status_code == 200
    [recorded] = _sent_applications()
    assert (recorded.job_key, recorded.company, recorded.mode) == (JOB.key, 'Globex', models.ApplicationMode.AUTO)
    job_store = store.JobStore(path=settings.DB_PATH)
    assert [job.key for job in job_store.with_status(statuses=[models.JobStatus.SENT])] == [JOB.key]
    job_store.close()
    assert not applications.files_dir(job_key=JOB.key).exists()
    assert notifier.messages == ['✅ Sent with autofill: Globex — Engineer']


def test_second_sent_report_is_answered_and_changes_nothing(server, notifier):
    """Checks that a repeated report, such as a double click, records and tells once."""
    # given
    _hand_over(JOB)
    first = httpx.post(f'{server}{_link_path(JOB)}/sent')

    # when
    second = httpx.post(f'{server}{_link_path(JOB)}/sent')

    # then
    assert (first.status_code, second.status_code) == (200, 200)
    assert len(_sent_applications()) == 1
    assert len(notifier.messages) == 1


@pytest.mark.parametrize('problem', ['bad signature', 'unknown job'])
def test_sent_report_of_a_bad_link_or_an_unknown_job_is_not_found_and_records_nothing(server, notifier, problem):
    """Checks that only a signed link of a handed-over job can record a sent form."""
    # given
    _hand_over(JOB)
    path = _link_path(JOB)[:-4] + '0000' if problem == 'bad signature' else _link_path(OTHER_JOB)

    # when
    response = httpx.post(f'{server}{path}/sent')

    # then
    assert response.status_code == 404
    assert _sent_applications() == []
    assert notifier.messages == []


def test_sent_data_cannot_be_read_with_a_get_and_fill_data_cannot_be_posted(server):
    """Checks the methods: a link opened by a chat app must never record a sent form."""
    # given
    _hand_over(JOB)

    # when
    get_sent = httpx.get(f'{server}{_link_path(JOB)}/sent')
    post_fill = httpx.post(f'{server}{_link_path(JOB)}/fill.json')

    # then
    assert (get_sent.status_code, post_fill.status_code) == (404, 404)
    assert _sent_applications() == []


def test_skipped_job_leaves_the_list_is_rejected_loses_its_files_and_frees_its_company(data_dir, notifier):
    """Checks that a removed job is gone for good and its company is not held in cooldown for a form that was not sent."""
    # given
    _hand_over(JOB)
    service = autofill.Autofill(open_store=lambda: store.JobStore(path=settings.DB_PATH), waiting_jobs=phone_server.list_assist_jobs, notify=notifier)

    # when
    result = service.skip(job_key=JOB.key)

    # then
    job_store = store.JobStore(path=settings.DB_PATH)
    rejected = job_store.with_status(statuses=[models.JobStatus.REJECTED])
    cooldown = submit_command.companies_in_cooldown(
        applications=job_store.applications(),
        now=datetime.datetime.now(tz=datetime.timezone.utc),
        statuses=submit_command.VACANCY_STATUSES,
    )
    job_store.close()
    assert result is True
    assert service.waiting_forms() == []
    assert [(job.key, job.reason) for job in rejected] == [(JOB.key, submit_command.SKIPPED_REASON)]
    assert not applications.files_dir(job_key=JOB.key).exists()
    assert cooldown == set()
    assert notifier.messages == []


def test_skip_of_an_unknown_job_returns_false_and_changes_nothing(data_dir, notifier):
    """Checks that a job the server does not hold is not recorded, and other jobs stay."""
    # given
    _hand_over(JOB)
    service = autofill.Autofill(open_store=lambda: store.JobStore(path=settings.DB_PATH), waiting_jobs=phone_server.list_assist_jobs, notify=notifier)

    # when
    result = service.skip(job_key=OTHER_JOB.key)

    # then
    job_store = store.JobStore(path=settings.DB_PATH)
    recorded = job_store.applications()
    job_store.close()
    assert result is False
    assert [item.job_key for item in recorded] == [JOB.key]
    assert [form.company for form in service.waiting_forms()] == ['Globex']
    assert applications.files_dir(job_key=JOB.key).exists()


def test_planned_fields_are_saved_with_label_kind_and_options(tmp_path):
    """Checks that the saved fields keep what another browser needs to find a planned field."""
    # given
    fields = [
        form_reader.FormField(
            field_id='f3', label='Country', kind=form_reader.FieldKind.SELECT, required=True, options=['Germany', 'France']
        )
    ]

    # when
    applications.save_form_fields(job_dir=tmp_path, fields=fields)

    # then
    assert applications.load_form_fields(job_dir=tmp_path) == {'f3': fields[0]}
    assert json.loads((tmp_path / applications.FORM_FIELDS_NAME).read_text())[0]['kind'] == 'select'


def test_broken_saved_fields_file_gives_none(tmp_path):
    """Checks that a damaged file is treated as no file, so the job is simply not offered."""
    # given
    (tmp_path / applications.FORM_FIELDS_NAME).write_text('[{"field_id": "f1"}]', encoding='utf-8')

    # then
    assert applications.load_form_fields(job_dir=tmp_path) is None


def test_fill_data_files_are_named_with_the_candidate_name(server, monkeypatch):
    """Checks that the extension uploads the files under the name that the employer sees."""
    # given
    _hand_over(JOB)
    monkeypatch.setattr(settings, 'CANDIDATE_NAME', 'Jane Doe')

    # when
    response = httpx.get(f'{server}{_link_path(JOB)}/fill.json')

    # then
    files = response.json()['files']
    assert [files['cv']['name'], files['cover_letter']['name']] == ['CV_Jane_Doe.pdf', 'Cover_Letter_Jane_Doe.pdf']
