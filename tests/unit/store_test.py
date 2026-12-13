import datetime
import pathlib
import sqlite3

import pytest

from job_autoapply import models, store


@pytest.fixture
def make_job():
    def _make_job(external_id: str) -> models.Job:
        return models.Job(
            source=models.SourceKind.GREENHOUSE,
            company='acme',
            external_id=external_id,
            title=f'Job {external_id}',
            location='Berlin',
            description='text',
            apply_url=f'https://example.com/{external_id}',
            published_at=None,
        )

    return _make_job


@pytest.fixture
def db_path(tmp_path: pathlib.Path) -> pathlib.Path:
    return tmp_path / 'state.sqlite3'


def test_add_returns_only_the_number_of_new_jobs(db_path, make_job):
    """Checks that known jobs are not counted again, so reports do not repeat them."""
    # given
    job_store = store.JobStore(path=db_path)
    job_store.add(jobs=[make_job('1')])

    # when
    new_count = job_store.add(jobs=[make_job('1'), make_job('2')])

    # then
    assert new_count == 1


def test_has_job_is_true_only_for_stored_jobs(db_path, make_job):
    """Checks the lookup that lets collectors skip detail requests of known jobs."""
    # given
    job_store = store.JobStore(path=db_path)
    job_store.add(jobs=[make_job('1')])

    # then
    assert (job_store.has_job(key=make_job('1').key), job_store.has_job(key=make_job('2').key)) == (True, False)


def test_added_job_stays_pending_after_it_was_collected_again(db_path, make_job):
    """Checks that collecting twice neither duplicates a job nor drops it from the queue."""
    # given
    job_store = store.JobStore(path=db_path)
    job_store.add(jobs=[make_job('1')])

    # when
    job_store.add(jobs=[make_job('1')])

    # then
    assert job_store.pending() == [make_job('1')]


def test_pending_jobs_survive_reopening_the_database(db_path, make_job):
    """Checks that a job not yet processed is still waiting in the next run."""
    # given
    first_store = store.JobStore(path=db_path)
    first_store.add(jobs=[make_job('1')])
    first_store.close()

    # when
    result = store.JobStore(path=db_path).pending()

    # then
    assert result == [make_job('1')]


def test_pending_returns_oldest_jobs_first(db_path, make_job):
    """Checks the order, so a capped run handles the oldest jobs first."""
    # given
    job_store = store.JobStore(path=db_path)
    job_store.add(jobs=[make_job('1'), make_job('2'), make_job('3')])

    # when
    result = job_store.pending()

    # then
    assert [job.external_id for job in result] == ['1', '2', '3']


def test_rejected_and_scored_jobs_are_not_pending(db_path, make_job):
    """Checks that a decided job leaves the queue and is not processed twice."""
    # given
    job_store = store.JobStore(path=db_path)
    job_store.add(jobs=[make_job('1'), make_job('2'), make_job('3')])

    # when
    job_store.mark_rejected(job=make_job('1'), reason='excluded company')
    job_store.mark_scored(job=make_job('2'), score=80, reason='good fit')

    # then
    assert [job.external_id for job in job_store.pending()] == ['3']


def test_rejected_job_is_not_added_back_as_pending(db_path, make_job):
    """Checks that collecting a rejected job again does not queue it again."""
    # given
    job_store = store.JobStore(path=db_path)
    job_store.add(jobs=[make_job('1')])
    job_store.mark_rejected(job=make_job('1'), reason='excluded company')

    # when
    new_count = job_store.add(jobs=[make_job('1')])

    # then
    assert new_count == 0
    assert job_store.pending() == []


def test_ready_to_prepare_returns_scored_jobs_above_the_threshold_best_first(db_path, make_job):
    """Checks the order and the threshold, so the best matches are prepared first and weak ones never."""
    # given
    job_store = store.JobStore(path=db_path)
    job_store.add(jobs=[make_job('1'), make_job('2'), make_job('3'), make_job('4')])
    job_store.mark_scored(job=make_job('1'), score=75, reason='fine')
    job_store.mark_scored(job=make_job('2'), score=90, reason='great')
    job_store.mark_scored(job=make_job('3'), score=40, reason='weak')

    # when
    jobs = job_store.ready_to_prepare(min_score=70)

    # then
    assert [(job.external_id, job.score, job.reason) for job in jobs] == [('2', 90, 'great'), ('1', 75, 'fine')]


def test_prepared_and_manual_jobs_are_not_prepared_again(db_path, make_job, tmp_path):
    """Checks that a finished job leaves the queue, so it is not tailored twice."""
    # given
    job_store = store.JobStore(path=db_path)
    job_store.add(jobs=[make_job('1'), make_job('2')])
    job_store.mark_scored(job=make_job('1'), score=80, reason='ok')
    job_store.mark_scored(job=make_job('2'), score=80, reason='ok')

    # when
    job_store.mark_prepared(job=make_job('1'), files_dir=tmp_path / 'one')
    job_store.mark_manual(job=make_job('2'), reason='fact check failed')

    # then
    assert job_store.ready_to_prepare(min_score=0) == []


def test_store_adds_files_dir_column_to_an_old_database(db_path, make_job, tmp_path):
    """Checks that a database made before the column existed still opens and can store the folder."""
    # given
    connection = sqlite3.connect(db_path)
    connection.execute(store.CREATE_JOBS_TABLE.replace(',\n    files_dir TEXT', ''))
    connection.commit()
    connection.close()

    # when
    job_store = store.JobStore(path=db_path)
    job_store.add(jobs=[make_job('1')])
    job_store.mark_scored(job=make_job('1'), score=80, reason='ok')
    job_store.mark_prepared(job=make_job('1'), files_dir=tmp_path / 'one')

    # then
    stored = sqlite3.connect(db_path).execute('SELECT files_dir FROM jobs').fetchall()
    assert stored == [(str(tmp_path / 'one'),)]


def test_store_adds_submit_failures_column_to_an_old_database(db_path, make_job):
    """Checks that a database made before the column existed opens, keeps its jobs and counts failures from zero."""
    # given
    connection = sqlite3.connect(db_path)
    connection.execute(store.CREATE_JOBS_TABLE.replace(',\n    submit_failures INTEGER NOT NULL DEFAULT 0', ''))
    connection.commit()
    connection.close()
    job_store = store.JobStore(path=db_path)
    job_store.add(jobs=[make_job('1')])

    # when
    counts = [job_store.add_submit_failure(job=make_job('1')), job_store.add_submit_failure(job=make_job('1'))]

    # then
    assert counts == [1, 2]
    assert job_store.pending() == [make_job('1')]


def test_store_renames_ats_column_in_an_old_database(db_path, make_job):
    """Checks that a database made before the column was renamed still opens and keeps its jobs."""
    # given
    connection = sqlite3.connect(db_path)
    connection.execute(store.CREATE_JOBS_TABLE.replace('    source TEXT', '    ats TEXT'))
    connection.commit()
    connection.close()

    # when
    job_store = store.JobStore(path=db_path)
    job_store.add(jobs=[make_job('1')])

    # then
    assert job_store.pending() == [make_job('1')]


def test_same_board_added_twice_is_stored_once(db_path):
    """Checks that finding a board again does not duplicate it, so it is not collected twice."""
    # given
    job_store = store.JobStore(path=db_path)

    # when
    first_is_new = job_store.add_board(
        source=models.SourceKind.LEVER, slug='initech', company='Initech', origin=models.BoardOrigin.DISCOVERED
    )
    second_is_new = job_store.add_board(
        source=models.SourceKind.LEVER, slug='initech', company='Initech Inc', origin=models.BoardOrigin.DISCOVERED
    )

    # then
    assert (first_is_new, second_is_new) == (True, False)
    assert job_store.boards() == [
        models.KnownBoard(source=models.SourceKind.LEVER, slug='initech', company='Initech')
    ]


def test_boards_survive_reopening_the_database(db_path):
    """Checks that discovered boards are still known in the next run."""
    # given
    store.JobStore(path=db_path).add_board(
        source=models.SourceKind.ASHBY, slug='globex', company='Globex', origin=models.BoardOrigin.DISCOVERED
    )

    # when
    boards = store.JobStore(path=db_path).boards()

    # then
    assert [board.company for board in boards] == ['Globex']


def _make_application(job_key: str = 'greenhouse:acme:1', status: models.ApplicationStatus = models.ApplicationStatus.SENT):
    return models.Application(
        job_key=job_key,
        company='acme',
        title='Job 1',
        source=models.SourceKind.GREENHOUSE,
        apply_url='https://example.com/1',
        mode=models.ApplicationMode.AUTO,
        status=status,
        reason=None,
        screenshot_path=pathlib.Path('/tmp/form.png'),
        attempted_at=datetime.datetime(2026, 12, 9, 10, 0, tzinfo=datetime.timezone.utc),
    )


def test_saved_application_survives_reopening_the_database(db_path):
    """Checks that the application log is kept between runs, because the daily cap and the cooldown read it."""
    # given
    first_store = store.JobStore(path=db_path)
    first_store.save_application(application=_make_application())
    first_store.close()

    # when
    applications = store.JobStore(path=db_path).applications()

    # then
    assert applications == [_make_application()]


def test_second_attempt_for_the_same_job_replaces_the_first(db_path):
    """Checks that a job has one application row, so a retry does not count twice in the stats."""
    # given
    job_store = store.JobStore(path=db_path)
    job_store.save_application(application=_make_application(status=models.ApplicationStatus.FILLED))

    # when
    job_store.save_application(application=_make_application(status=models.ApplicationStatus.SENT))

    # then
    assert [application.status for application in job_store.applications()] == [models.ApplicationStatus.SENT]


def test_with_status_returns_only_jobs_in_the_given_statuses_best_score_first(db_path, make_job, tmp_path):
    """Checks the selection of jobs for submitting: right statuses, best match first."""
    # given
    job_store = store.JobStore(path=db_path)
    job_store.add(jobs=[make_job('1'), make_job('2'), make_job('3')])
    for external_id, score in (('1', 70), ('2', 90), ('3', 80)):
        job_store.mark_scored(job=make_job(external_id), score=score, reason='ok')
    job_store.mark_prepared(job=make_job('1'), files_dir=tmp_path)
    job_store.mark_prepared(job=make_job('2'), files_dir=tmp_path)
    job_store.mark_filled(job=make_job('2'))

    # when
    jobs = job_store.with_status(statuses=[models.JobStatus.PREPARED, models.JobStatus.FILLED])

    # then
    assert [(job.external_id, job.score) for job in jobs] == [('2', 90), ('1', 70)]


def test_sent_job_leaves_the_submit_queue(db_path, make_job, tmp_path):
    """Checks that a sent job is never selected for submitting again."""
    # given
    job_store = store.JobStore(path=db_path)
    job_store.add(jobs=[make_job('1')])
    job_store.mark_prepared(job=make_job('1'), files_dir=tmp_path)

    # when
    job_store.mark_sent(job=make_job('1'))

    # then
    assert job_store.with_status(statuses=[models.JobStatus.PREPARED, models.JobStatus.FILLED]) == []


def test_new_jobs_are_counted_per_source_since_the_given_time(db_path, make_job):
    """Checks the per-source counts of the report: only jobs first seen after the run started."""
    # given
    job_store = store.JobStore(path=db_path)
    old_job = make_job('1')
    job_store.add(jobs=[old_job])
    _set_first_seen(db_path, old_job.key, days_ago=1)
    started_at = datetime.datetime.now(tz=datetime.timezone.utc)
    job_store.add(jobs=[make_job('2'), make_job('3')])

    # when
    counts = job_store.count_new_by_source(since=started_at)

    # then
    assert counts == {'greenhouse': 2}


def test_structured_salary_is_kept_for_jobs_and_for_leads_that_become_jobs(db_path, make_job):
    """Checks that the salary reaches the rules also for an aggregator job that was queued as a lead first."""
    # given
    job = make_job('1')
    job.max_yearly_salary = 90000
    job.salary_currency = 'EUR'
    job.ats_board_slug = 'acme'
    job.ats_board_region = 'eu'
    lead = make_job('2')
    lead.max_yearly_salary = 70000
    lead.salary_currency = 'GBP'
    job_store = store.JobStore(path=db_path)

    # when
    job_store.add(jobs=[job])
    job_store.add_leads(jobs=[lead])
    pending_leads = job_store.pending_leads(limit=10)

    # then
    assert job_store.pending() == [job]
    assert pending_leads == [lead]


def test_store_adds_salary_columns_to_an_old_database(db_path, make_job):
    """Checks that the real database from before the salary columns opens and keeps working."""
    # given
    connection = sqlite3.connect(db_path)
    for create in (store.CREATE_JOBS_TABLE, store.CREATE_LEADS_TABLE):
        connection.execute(
            create.replace(
                ',\n    max_yearly_salary INTEGER,\n    salary_currency TEXT,\n    ats_board_slug TEXT,\n    ats_board_region TEXT',
                '',
            ).replace(
                ',\n    submit_failures INTEGER NOT NULL DEFAULT 0', ''
            )
        )
    connection.commit()
    connection.close()

    # when
    job_store = store.JobStore(path=db_path)
    job_store.add(jobs=[make_job('1')])
    job_store.add_leads(jobs=[make_job('2')])

    # then
    assert job_store.pending() == [make_job('1')]
    assert job_store.pending_leads(limit=10) == [make_job('2')]


def test_board_slug_is_saved_in_lower_case_and_a_case_variant_is_not_added(db_path):
    """Checks that Acme and acme are one board, so its jobs are not collected twice."""
    # given
    job_store = store.JobStore(path=db_path)

    # when
    first = job_store.add_board(
        source=models.SourceKind.GREENHOUSE, slug='Acme', company='Acme', origin=models.BoardOrigin.PROFILE
    )
    second = job_store.add_board(
        source=models.SourceKind.GREENHOUSE, slug='acme', company='Acme', origin=models.BoardOrigin.DISCOVERED
    )

    # then
    assert (first, second) == (True, False)
    assert [board.slug for board in job_store.boards()] == ['acme']


def test_case_variant_of_a_board_saved_by_an_older_version_is_not_added(db_path):
    """Checks that a mixed-case slug already in the real database still blocks its lower-case twin."""
    # given
    job_store = store.JobStore(path=db_path)
    with sqlite3.connect(db_path) as connection:
        connection.execute(store.INSERT_BOARD, ('greenhouse', 'Acme', 'Acme', 'profile', '2024-01-01T00:00:00+00:00', 'us'))

    # when
    added = job_store.add_board(
        source=models.SourceKind.GREENHOUSE, slug='acme', company='Acme', origin=models.BoardOrigin.DISCOVERED
    )

    # then
    assert added is False
    assert [board.slug for board in job_store.boards()] == ['Acme']


def test_board_region_is_kept_and_an_old_boards_table_gets_the_us_region(db_path):
    """Checks that EU boards remember their region, and that boards saved before the column are US boards."""
    # given
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            store.CREATE_BOARDS_TABLE.replace("    region TEXT NOT NULL DEFAULT 'us',\n", '')
        )
        connection.execute(
            'INSERT INTO boards (source, slug, company, origin, first_seen_at) VALUES (?, ?, ?, ?, ?)',
            ('greenhouse', 'oldco', 'Oldco', 'profile', '2024-01-01T00:00:00+00:00'),
        )
    job_store = store.JobStore(path=db_path)

    # when
    job_store.add_board(
        source=models.SourceKind.GREENHOUSE,
        slug='eurco',
        company='Eurco',
        origin=models.BoardOrigin.DISCOVERED,
        region='eu',
    )

    # then
    assert [(board.slug, board.region) for board in job_store.boards()] == [('oldco', 'us'), ('eurco', 'eu')]


def _set_first_seen(path: pathlib.Path, key: str, days_ago: int) -> None:
    seen = (datetime.datetime.now(tz=datetime.timezone.utc) - datetime.timedelta(days=days_ago)).isoformat()
    with sqlite3.connect(path) as connection:
        connection.execute('UPDATE jobs SET first_seen_at = ? WHERE key = ?', (seen, key))


def _descriptions(path: pathlib.Path) -> dict[str, str]:
    with sqlite3.connect(path) as connection:
        return dict(connection.execute('SELECT external_id, description FROM jobs').fetchall())


def test_description_is_cleared_only_for_old_rejected_jobs(tmp_path, make_job):
    """Checks that the text goes only where it is never read again, and the row stays to block a second collect."""
    # given
    path = tmp_path / 'state.sqlite3'
    job_store = store.JobStore(path=path)
    jobs = {name: make_job(name) for name in ('old_rejected', 'new_rejected', 'old_scored')}
    job_store.add(jobs=list(jobs.values()))
    job_store.mark_rejected(job=jobs['old_rejected'], reason='x')
    job_store.mark_rejected(job=jobs['new_rejected'], reason='x')
    job_store.mark_scored(job=jobs['old_scored'], score=80, reason='ok')
    _set_first_seen(path, jobs['old_rejected'].key, days_ago=40)
    _set_first_seen(path, jobs['old_scored'].key, days_ago=40)
    cutoff = datetime.datetime.now(tz=datetime.timezone.utc) - datetime.timedelta(days=30)

    # when
    cleared_count = job_store.clear_old_rejected_descriptions(older_than=cutoff)

    # then
    assert cleared_count == 1
    assert _descriptions(path) == {'old_rejected': '', 'new_rejected': 'text', 'old_scored': 'text'}
    assert job_store.has_job(key=jobs['old_rejected'].key)


def test_vacuum_runs_only_when_enough_pages_are_free(tmp_path, make_job, caplog):
    """Checks the free-page share rule: a compact file is left alone, a file with many free pages is shrunk and logged."""
    # given
    caplog.set_level('INFO')
    path = tmp_path / 'state.sqlite3'
    job_store = store.JobStore(path=path)
    big_jobs = [make_job(str(number)) for number in range(200)]
    for job in big_jobs:
        job.description = 'x' * 5000
    job_store.add(jobs=big_jobs)
    compact_result = job_store.vacuum_if_sparse(min_free_share=0.2)
    with sqlite3.connect(path) as connection:
        connection.execute('DELETE FROM jobs')
    size_before = path.stat().st_size

    # when
    sparse_result = job_store.vacuum_if_sparse(min_free_share=0.2)

    # then
    assert (compact_result, sparse_result) == (False, True)
    assert path.stat().st_size < size_before
    assert any('database vacuumed' in record.getMessage() for record in caplog.records)


def test_pending_leads_come_newest_first(db_path, make_job):
    """Checks the lead order, so fresh leads are looked up before old ones that keep failing."""
    # given
    job_store = store.JobStore(path=db_path)
    job_store.add_leads(jobs=[make_job('1')])
    job_store.add_leads(jobs=[make_job('2')])

    # when
    pending_leads = job_store.pending_leads(limit=10)

    # then
    assert [lead.external_id for lead in pending_leads] == ['2', '1']


def test_new_boards_are_counted_per_source_since_the_given_time(db_path):
    """Checks the per-source counts of new companies: only boards first seen at or after the given time."""
    # given
    job_store = store.JobStore(path=db_path)
    job_store.add_board(
        source=models.SourceKind.GREENHOUSE, slug='old', company='Old', origin=models.BoardOrigin.DISCOVERED
    )
    started_at = datetime.datetime.now(tz=datetime.timezone.utc)
    yesterday = started_at - datetime.timedelta(days=1)
    with sqlite3.connect(db_path) as connection:
        connection.execute('UPDATE boards SET first_seen_at = ? WHERE slug = ?', (yesterday.isoformat(), 'old'))
    for source, slug in [(models.SourceKind.GREENHOUSE, 'a'), (models.SourceKind.GREENHOUSE, 'b'), (models.SourceKind.LEVER, 'c')]:
        job_store.add_board(source=source, slug=slug, company=slug, origin=models.BoardOrigin.DISCOVERED)

    # when
    counts = job_store.count_new_boards_by_source(since=started_at)

    # then
    assert counts == {'greenhouse': 2, 'lever': 1}


def test_saved_company_size_is_read_back(db_path):
    """Checks that the size and its evidence survive a reopen of the store."""
    # given
    job_store = store.JobStore(path=db_path)
    job_store.save_company_size(company='acme', size=models.CompanySize(employees=300, evidence='known'))
    job_store.close()

    # when
    sizes = store.JobStore(path=db_path).company_sizes()

    # then
    assert sizes == {'acme': models.CompanySize(employees=300, evidence='known')}


def test_saving_a_company_size_again_replaces_the_old_row(db_path):
    """Checks that a company keeps one row with the newest answer."""
    # given
    job_store = store.JobStore(path=db_path)
    job_store.save_company_size(company='acme', size=models.CompanySize(employees=None, evidence='unknown'))

    # when
    job_store.save_company_size(company='acme', size=models.CompanySize(employees=300, evidence='known'))

    # then
    assert job_store.company_sizes() == {'acme': models.CompanySize(employees=300, evidence='known')}


def test_mail_checks_are_remembered_between_openings(db_path):
    """Checks that a decided mail is still known after a restart."""
    # given
    received_at = datetime.datetime(2026, 12, 10, 12, 0, tzinfo=datetime.timezone.utc)
    first = store.JobStore(path=db_path)
    first.save_mail_check(message_id='<a@x>', received_at=received_at, kind='noise')
    first.close()

    # when
    second = store.JobStore(path=db_path)

    # then
    assert second.checked_mail_ids() == {'<a@x>'}


def test_saving_the_same_mail_check_twice_keeps_one_row(db_path):
    """Checks that a repeated decision does not fail on the primary key."""
    # given
    received_at = datetime.datetime(2026, 12, 10, 12, 0, tzinfo=datetime.timezone.utc)
    job_store = store.JobStore(path=db_path)

    # when
    job_store.save_mail_check(message_id='<a@x>', received_at=received_at, kind='hr')
    job_store.save_mail_check(message_id='<a@x>', received_at=received_at, kind='hr')

    # then
    assert job_store.checked_mail_ids() == {'<a@x>'}
