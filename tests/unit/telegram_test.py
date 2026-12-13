import datetime
import io
import json
import logging
import os
import zipfile

import httpx
import pytest

import job_autoapply.__main__
from job_autoapply import applications, models, run_command, run_files, settings, stats, telegram

TOKEN = '123456:SECRET-token'
EMPTY_STATS = stats.compute(applications=[], now=datetime.datetime.now(tz=datetime.timezone.utc))


class FakeTelegram:
    """Record the calls to the Bot API and answer with the given statuses, the last one repeats."""

    def __init__(self, statuses: list[int] | None = None):
        self.statuses = statuses or [200]
        self.requests: list[httpx.Request] = []
        self.client = httpx.Client(transport=httpx.MockTransport(self._handle))

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status = self.statuses[min(len(self.requests), len(self.statuses)) - 1]
        if status == 0:
            raise httpx.ConnectError('cannot connect', request=request)
        return httpx.Response(status, json={'ok': status == 200, 'result': {'message_id': 7}})

    def bodies(self) -> list[dict]:
        return [json.loads(request.content) for request in self.requests]


class FakeSleep:
    def __init__(self):
        self.pauses: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.pauses.append(seconds)


@pytest.fixture(autouse=True)
def configured_telegram(monkeypatch):
    monkeypatch.setattr(settings, 'TELEGRAM_BOT_TOKEN', TOKEN)
    monkeypatch.setattr(settings, 'TELEGRAM_CHAT_ID', '42')
    monkeypatch.setattr(settings, 'SUBMIT_MODE', models.SubmitMode.AUTO)


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    """Keep the run files of these tests away from the real data folder."""
    monkeypatch.setattr(settings, 'DATA_DIR', tmp_path / 'data')


@pytest.fixture
def fake_telegram() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def fake_sleep() -> FakeSleep:
    return FakeSleep()


def test_run_is_reported_with_exactly_one_html_message_without_link_preview(fake_telegram, fake_sleep):
    """Checks that the whole report is one sendMessage, so the chat is not flooded."""
    # given
    application = models.Application(
        job_key='greenhouse:acme:1',
        company='Acme',
        title='Engineer',
        source=models.SourceKind.GREENHOUSE,
        apply_url='https://example.com/1',
        mode=models.ApplicationMode.AUTO,
        status=models.ApplicationStatus.SENT,
        attempted_at=datetime.datetime.now(tz=datetime.timezone.utc),
        screenshot_path=None,
    )
    summary = run_command.RunSummary(applications=[application])

    # when
    telegram.send_run_report(client=fake_telegram.client, summary=summary, run_stats=EMPTY_STATS, sleep=fake_sleep)

    # then
    [request] = fake_telegram.requests
    [body] = fake_telegram.bodies()
    assert request.url.path == f'/bot{TOKEN}/sendMessage'
    assert (body['chat_id'], body['parse_mode'], body['link_preview_options']) == ('42', 'HTML', {'is_disabled': True})
    assert body['text'].startswith('✅ <b>1 sent</b>')


def test_nothing_is_sent_and_one_info_line_is_logged_without_a_token(fake_telegram, monkeypatch, caplog):
    """Checks that a setup without Telegram still runs: no calls, a single info line."""
    # given
    monkeypatch.setattr(settings, 'TELEGRAM_BOT_TOKEN', '')
    caplog.set_level(logging.INFO)

    # when
    telegram.send_run_report(client=fake_telegram.client, summary=run_command.RunSummary(), run_stats=EMPTY_STATS)

    # then
    assert fake_telegram.requests == []
    assert [record.levelno for record in caplog.records] == [logging.INFO]


def test_network_error_is_retried_and_the_report_is_sent_when_telegram_answers(fake_sleep):
    """Checks that one transient connect error does not lose the report."""
    # given
    fake_telegram = FakeTelegram(statuses=[0, 502, 200])

    # when
    telegram.send_run_report(
        client=fake_telegram.client, summary=run_command.RunSummary(), run_stats=EMPTY_STATS, sleep=fake_sleep
    )

    # then
    assert len(fake_telegram.requests) == 3
    assert fake_sleep.pauses == [telegram.RETRY_PAUSE_SECONDS] * 2


def test_retries_stop_after_three_attempts_and_the_run_does_not_fail(caplog, fake_sleep):
    """Checks that a Telegram outage costs three calls at most and logs only the error class, never the token."""
    # given
    fake_telegram = FakeTelegram(statuses=[0])
    caplog.set_level(logging.DEBUG)

    # when
    telegram.send_run_report(
        client=fake_telegram.client, summary=run_command.RunSummary(), run_stats=EMPTY_STATS, sleep=fake_sleep
    )

    # then
    assert len(fake_telegram.requests) == telegram.MAX_ATTEMPTS
    assert 'ConnectError' in caplog.text
    assert TOKEN not in caplog.text


def test_token_is_never_logged_or_printed_when_telegram_answers_401_and_there_is_no_retry(caplog, capsys, fake_sleep):
    """Checks that the token in the URL path does not leak into logs, and that a client error is not retried."""
    # given
    fake_telegram = FakeTelegram(statuses=[401])
    caplog.set_level(logging.DEBUG)
    for http_logger in job_autoapply.__main__.HTTP_LOGGERS:
        caplog.set_level(logging.WARNING, logger=http_logger)

    # when
    telegram.send_run_report(
        client=fake_telegram.client, summary=run_command.RunSummary(), run_stats=EMPTY_STATS, sleep=fake_sleep
    )

    # then
    captured = capsys.readouterr()
    assert TOKEN not in caplog.text + captured.out + captured.err
    assert 'status=401' in caplog.text
    assert len(fake_telegram.requests) == 1


def test_run_with_hand_overs_still_sends_exactly_one_message(fake_telegram, fake_sleep):
    """Checks that hand-overs are lines of the report and get no messages or documents of their own."""
    # given
    hand_overs = [
        run_command.ManualJob(company=f'Globex{number}', title='Engineer', reason='captcha', apply_url='https://example.com')
        for number in range(3)
    ]

    # when
    telegram.send_run_report(
        client=fake_telegram.client,
        summary=run_command.RunSummary(hand_overs=hand_overs),
        run_stats=EMPTY_STATS,
        sleep=fake_sleep,
    )

    # then
    [request] = fake_telegram.requests
    assert request.url.path == f'/bot{TOKEN}/sendMessage'
    assert fake_sleep.pauses == []


def test_short_message_is_sent_as_plain_text_and_a_failing_telegram_does_not_raise(fake_sleep):
    """Checks the short message: plain text, and no error even when Telegram is down."""
    # given
    working = FakeTelegram()
    broken = FakeTelegram(statuses=[0])

    # when
    telegram.send_message(client=working.client, text='\u2705 Sent from the phone: Acme \u2014 Engineer', sleep=fake_sleep)
    telegram.send_message(client=broken.client, text='\u274c Not sent: Acme \u2014 captcha', sleep=fake_sleep)

    # then
    assert working.bodies() == [{'chat_id': '42', 'text': '\u2705 Sent from the phone: Acme \u2014 Engineer'}]
    assert len(broken.requests) == telegram.MAX_ATTEMPTS


def _sent_summary(job_key: str = 'greenhouse:acme:1', company: str = 'Acme') -> run_command.RunSummary:
    application = models.Application(
        job_key=job_key,
        company=company,
        title='Engineer',
        source=models.SourceKind.GREENHOUSE,
        apply_url='https://example.com/1',
        mode=models.ApplicationMode.AUTO,
        status=models.ApplicationStatus.SENT,
        attempted_at=datetime.datetime.now(tz=datetime.timezone.utc),
        screenshot_path=None,
    )
    return run_command.RunSummary(applications=[application])


def _write_files(job_key: str, files: dict[str, bytes]) -> None:
    job_dir = applications.files_dir(job_key=job_key)
    job_dir.mkdir(parents=True)
    for name, content in files.items():
        (job_dir / name).write_bytes(content)


def _zip_of(request: httpx.Request) -> zipfile.ZipFile:
    """Cut the zip out of the multipart body; the archive is read from its end, so the closing boundary is fine."""
    start = request.content.index(b'PK\x03\x04')
    return zipfile.ZipFile(io.BytesIO(request.content[start:]))


def test_files_of_the_run_follow_the_report_as_one_zip_reply(fake_telegram, fake_sleep):
    """Checks one sendDocument with no caption, as a reply to the report, holding only the allowed files."""
    # given
    job_key = 'greenhouse:acme:1'
    allowed_and_not = {'cv.pdf': b'pdf', 'cv.md': b'md', 'form_plan.json': b'{}', 'form.png': b'png', 'notes.txt': b'x'}
    _write_files(job_key, allowed_and_not)

    # when
    telegram.send_run_report(client=fake_telegram.client, summary=_sent_summary(), run_stats=EMPTY_STATS, sleep=fake_sleep)

    # then
    _, document_request = fake_telegram.requests
    folder = run_files.folder_name(company='Acme', job_key=job_key)
    assert document_request.url.path == f'/bot{TOKEN}/sendDocument'
    assert b'name="reply_parameters"' in document_request.content
    assert b'"message_id": 7' in document_request.content
    assert b'name="caption"' not in document_request.content
    assert sorted(_zip_of(document_request).namelist()) == [f'{folder}/cv.md', f'{folder}/cv.pdf', f'{folder}/form.png']


def test_folder_names_hold_only_safe_characters_and_differ_per_job():
    """Checks the folder name: no slashes or spaces from the company, and two jobs of one company do not clash."""
    # when
    first = run_files.folder_name(company='Ac/me Corp.', job_key='ashby:acme:1')
    second = run_files.folder_name(company='Ac/me Corp.', job_key='ashby:acme:2')

    # then
    assert first.startswith('ac-me-corp-')
    assert first != second
    assert all(character.isalnum() or character == '-' for character in first)


def test_no_document_is_sent_when_the_jobs_have_no_files(fake_telegram, fake_sleep):
    """Checks that a run without files sends the report only."""
    # when
    telegram.send_run_report(client=fake_telegram.client, summary=_sent_summary(), run_stats=EMPTY_STATS, sleep=fake_sleep)

    # then
    assert len(fake_telegram.requests) == 1


def test_hand_overs_and_jobs_that_need_a_look_are_in_the_zip_too(fake_telegram, fake_sleep):
    """Checks that the zip covers every job of the report lists, found by its job key."""
    # given
    _write_files('ashby:globex:1', {'cv.pdf': b'pdf'})
    _write_files('lever:initech:2', {'cover_letter.md': b'letter'})
    summary = run_command.RunSummary(
        hand_overs=[run_command.ManualJob(company='Globex', title='E', reason='captcha', apply_url='u', job_key='ashby:globex:1')],
        manual=[run_command.ManualJob(company='Initech', title='E', reason='fact check', apply_url='u', job_key='lever:initech:2')],
    )

    # when
    telegram.send_run_report(client=fake_telegram.client, summary=summary, run_stats=EMPTY_STATS, sleep=fake_sleep)

    # then
    names = _zip_of(fake_telegram.requests[1]).namelist()
    assert sorted(name.split('/')[0].rsplit('-', 1)[0] for name in names) == ['globex', 'initech']


def test_zip_over_the_size_limit_is_sent_without_screenshots(fake_telegram, fake_sleep, monkeypatch):
    """Checks the size fallback, because Telegram refuses a big file and the CV matters more than the pictures."""
    # given
    monkeypatch.setattr(run_files, 'MAX_ZIP_BYTES', 2000)
    _write_files('greenhouse:acme:1', {'cv.pdf': b'pdf', 'form.png': os.urandom(5000)})

    # when
    telegram.send_run_report(client=fake_telegram.client, summary=_sent_summary(), run_stats=EMPTY_STATS, sleep=fake_sleep)

    # then
    assert [name.split('/')[-1] for name in _zip_of(fake_telegram.requests[1]).namelist()] == ['cv.pdf']


def test_refused_document_is_logged_and_does_not_raise(fake_sleep, caplog):
    """Checks that the report stays sent when Telegram refuses the zip."""
    # given
    refusing = FakeTelegram(statuses=[200, 400])
    _write_files('greenhouse:acme:1', {'cv.pdf': b'pdf'})

    # when
    telegram.send_run_report(client=refusing.client, summary=_sent_summary(), run_stats=EMPTY_STATS, sleep=fake_sleep)

    # then
    assert [request.url.path.rsplit('/', 1)[-1] for request in refusing.requests] == ['sendMessage', 'sendDocument']
    assert any('status=400' in record.getMessage() for record in caplog.records)


def test_crash_while_packing_the_files_is_logged_and_does_not_raise(fake_telegram, fake_sleep, monkeypatch, caplog):
    """Checks that a broken packing never fails the run, whose report is already out."""
    # given
    def broken_zip(summary):
        raise OSError('disk')

    monkeypatch.setattr(run_files, 'build_zip', broken_zip)

    # when
    telegram.send_run_report(client=fake_telegram.client, summary=_sent_summary(), run_stats=EMPTY_STATS, sleep=fake_sleep)

    # then
    assert len(fake_telegram.requests) == 1
    assert any('files are not sent' in record.getMessage() for record in caplog.records)


def test_files_of_a_sent_job_are_deleted_after_the_zip_reached_telegram(fake_telegram, fake_sleep):
    """Checks that the small disk is freed once the person has the files in the zip."""
    # given
    _write_files('greenhouse:acme:1', {'cv.pdf': b'pdf'})

    # when
    telegram.send_run_report(client=fake_telegram.client, summary=_sent_summary(), run_stats=EMPTY_STATS, sleep=fake_sleep)

    # then
    assert len(fake_telegram.requests) == 2
    assert not applications.files_dir(job_key='greenhouse:acme:1').exists()


def test_files_are_kept_when_the_zip_was_not_sent(fake_sleep):
    """Checks that nothing is deleted if the person did not get the files; the age rule removes them later."""
    # given
    refusing = FakeTelegram(statuses=[200, 400])
    _write_files('greenhouse:acme:1', {'cv.pdf': b'pdf'})

    # when
    telegram.send_run_report(client=refusing.client, summary=_sent_summary(), run_stats=EMPTY_STATS, sleep=fake_sleep)

    # then
    assert applications.files_dir(job_key='greenhouse:acme:1').is_dir()


def test_files_of_a_hand_over_are_kept_after_the_zip(fake_telegram, fake_sleep):
    """Checks that only a sent job loses its files, because a hand-over still waits for the person."""
    # given
    _write_files('ashby:globex:1', {'cv.pdf': b'pdf'})
    summary = run_command.RunSummary(
        hand_overs=[run_command.ManualJob(company='Globex', title='E', reason='captcha', apply_url='u', job_key='ashby:globex:1')]
    )

    # when
    telegram.send_run_report(client=fake_telegram.client, summary=summary, run_stats=EMPTY_STATS, sleep=fake_sleep)

    # then
    assert len(fake_telegram.requests) == 2
    assert applications.files_dir(job_key='ashby:globex:1').is_dir()


def test_zip_holds_the_cv_and_the_cover_letter_with_the_candidate_name(fake_telegram, fake_sleep, monkeypatch):
    """Checks that the person gets the files under the names that the employer sees."""
    # given
    monkeypatch.setattr(settings, 'CANDIDATE_NAME', 'Jane Doe')
    job_key = 'greenhouse:acme:1'
    _write_files(job_key, {'cv.pdf': b'pdf', 'cover_letter.pdf': b'pdf', 'cv.md': b'md'})

    # when
    telegram.send_run_report(client=fake_telegram.client, summary=_sent_summary(), run_stats=EMPTY_STATS, sleep=fake_sleep)

    # then
    folder = run_files.folder_name(company='Acme', job_key=job_key)
    assert sorted(_zip_of(fake_telegram.requests[1]).namelist()) == [
        f'{folder}/CV_Jane_Doe.pdf',
        f'{folder}/Cover_Letter_Jane_Doe.pdf',
        f'{folder}/cv.md',
    ]
