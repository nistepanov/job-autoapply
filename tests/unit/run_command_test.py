import contextlib
import datetime
import logging
import os
import pathlib
import sqlite3

import httpx
import pytest

from job_autoapply import applications, ats_forms, company_size, form_reader, llm, models, pdf, phone_link, run_command, run_deadline, settings, store, submit_command


@pytest.fixture
def profile(make_profile) -> models.Profile:
    return make_profile(
        roles=['Backend Engineer'],
        levels=['senior'],
        title_keywords=['engineer'],
        title_stop_words=['manager'],
        locations=[
            models.Location(country='Germany', aliases=['Berlin'], visa_needed=True),
            models.Location(city='Remote'),
        ],
        target_companies=[
            models.TargetCompany(
                name='Acme', source=models.JobSource(ats=models.SourceKind.GREENHOUSE, slug='acme')
            ),
            models.TargetCompany(
                name='Globex', source=models.JobSource(ats=models.SourceKind.ASHBY, slug='globex')
            ),
            models.TargetCompany(
                name='Initech', source=models.JobSource(ats=models.SourceKind.GREENHOUSE, slug='broken')
            ),
        ],
    )


@pytest.fixture
def job_store(tmp_path: pathlib.Path) -> store.JobStore:
    return store.JobStore(path=tmp_path / 'state.sqlite3')


SOURCE_CV = """\
# Jane Doe

## Work experience
### Acme — Engineer
- Cut costs by 30%
"""

NO_UNSUPPORTED_CLAIMS = {'unsupported_claims': []}


@pytest.fixture
def run(profile, job_store, make_client, fake_renderer, failing_form_opener, tmp_path, monkeypatch):
    """Run the pipeline once; collected jobs in order: Senior Backend Engineer, Data Engineer, Staff Software Engineer.

    Nothing is prepared unless a test lowers the score threshold.
    """
    monkeypatch.setattr(settings, 'DATA_DIR', tmp_path / 'data')
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 101)
    # The jobs of these tests are tailored, so their sources must be sent by the server
    monkeypatch.setattr(settings, 'AUTO_SUBMIT_SOURCES', ['greenhouse', 'ashby', 'lever'])

    def _run(fake_llm, cv_renderer=None, score_llm=None) -> run_command.RunSummary:
        summary = run_command.RunSummary()
        run_command.run(
            profile=profile,
            cv_text=SOURCE_CV,
            answers_text='',
            form_answers_text='',
            job_store=job_store,
            client=make_client(failing_slugs=('broken',)),
            llm_client=fake_llm,
            score_llm_client=score_llm or fake_llm,
            cv_renderer=cv_renderer or fake_renderer,
            letter_renderer=fake_renderer,
            form_opener=failing_form_opener,
            sleep=lambda seconds: None,
            summary=summary,
            deadline=run_deadline.RunDeadline(seconds=3600),
        )
        return summary

    return _run


def _answer(score: int = 80, sponsorship: str = 'offered', sponsorship_evidence: str = '') -> dict:
    return {
        'score': score,
        'reason': 'ok',
        'red_flags': [],
        'sponsorship': sponsorship,
        'sponsorship_evidence': sponsorship_evidence,
    }


def _tailoring(cv_markdown: str = SOURCE_CV, cover_letter: str = 'Dear team') -> dict:
    return {'cv_markdown': cv_markdown, 'cover_letter': cover_letter}


def _titles(jobs: list[models.Job]) -> list[str]:
    return [job.title for job in jobs]


def test_failing_company_does_not_stop_the_others(run, make_fake_llm, capsys):
    """Checks that one broken board does not lose the jobs of the other companies."""
    # when
    summary = run(make_fake_llm([_answer()] * 3))

    # then
    output = capsys.readouterr().out
    assert 'Initech' not in output
    assert 'Globex: 2 jobs, 2 new' in output
    assert summary.new_count == 5


def test_run_counts_the_companies_added_in_the_last_day(run, make_fake_llm, job_store, tmp_path):
    """Checks that the summary counts the new boards, so a broken discovery shows in the report."""
    # given
    job_store.add_board(
        source=models.SourceKind.LEVER, slug='older', company='Older', origin=models.BoardOrigin.DISCOVERED
    )
    with sqlite3.connect(tmp_path / 'state.sqlite3') as connection:
        connection.execute("UPDATE boards SET first_seen_at = '2020-01-01T00:00:00+00:00'")

    # when
    summary = run(make_fake_llm([_answer()] * 6))

    # then
    assert summary.new_companies_by_source == {'ashby': 1, 'greenhouse': 2}


def test_every_run_phase_logs_its_peak_memory(run, make_fake_llm, caplog):
    """Checks that each phase end is logged with the peak memory, to find which phase grows it."""
    # given
    caplog.set_level(logging.INFO, logger='job_autoapply.run_command')

    # when
    run(make_fake_llm([_answer()] * 3))

    # then
    phases = [
        record.getMessage().split()[2] for record in caplog.records if record.getMessage().startswith('phase done')
    ]
    assert phases == [
        'phase=collect_leads',
        'phase=resolve_leads',
        'phase=collect_boards',
        'phase=company_size_before_scoring',
        'phase=score',
        'phase=company_size',
        'phase=prepare',
        'phase=submit',
        'phase=hand_over',
    ]


def test_rules_rejected_jobs_are_not_scored(run, job_store, make_fake_llm):
    """Checks that jobs failing the rules never reach the LLM, which saves subscription limits."""
    # given
    fake_llm = make_fake_llm([_answer()] * 3)

    # when
    summary = run(fake_llm)

    # then
    assert len(fake_llm.prompts) == 3
    assert not any('Engineering Manager' in prompt or 'Product Designer' in prompt for prompt in fake_llm.prompts)
    assert summary.rejected_count == 2
    assert job_store.pending() == []


def test_scored_jobs_are_listed_with_highest_score_first(run, make_fake_llm, capsys):
    """Checks the summary order, so the best match is at the top of the report."""
    # when
    run(make_fake_llm([_answer(score=75), _answer(score=90), _answer(score=60)]))

    # then
    lines = capsys.readouterr().out.splitlines()
    assert lines[-3:] == ['  90 Data Engineer', '  75 Staff Software Engineer', '  60 Senior Backend Engineer']


def test_failed_scoring_leaves_job_pending_and_it_is_scored_on_next_run(run, job_store, make_fake_llm):
    """Checks that an LLM failure does not lose a job: the next run picks it up again."""
    # given
    first_summary = run(make_fake_llm([llm.LlmError('limit'), _answer(), _answer()]))

    # when
    second_summary = run(make_fake_llm([_answer(score=70)]))

    # then
    assert first_summary.pending_count == 1
    assert [scored.title for scored in second_summary.scored] == ['Staff Software Engineer']
    assert second_summary.pending_count == 0
    assert second_summary.new_count == 0


def test_scoring_stops_after_failures_in_a_row(run, job_store, make_fake_llm, monkeypatch):
    """Checks that a likely hit subscription limit stops the run instead of failing every job."""
    # given
    monkeypatch.setattr(settings, 'MAX_LLM_FAILURES_IN_ROW', 2)
    fake_llm = make_fake_llm([llm.LlmError('limit'), llm.LlmError('limit')])

    # when
    summary = run(fake_llm)

    # then
    assert len(fake_llm.prompts) == 2
    assert summary.scored == []
    assert summary.pending_count == 3
    assert (summary.llm_limit_reached, summary.llm_stopped) == (True, True)


def test_failures_without_a_limit_message_stop_scoring_but_do_not_claim_the_limit(run, make_fake_llm, monkeypatch):
    """Checks that the report names a limit only when the LLM error says so."""
    # given
    monkeypatch.setattr(settings, 'MAX_LLM_FAILURES_IN_ROW', 2)
    fake_llm = make_fake_llm([llm.LlmError('timed out'), llm.LlmError('timed out')])

    # when
    summary = run(fake_llm)

    # then
    assert (summary.llm_limit_reached, summary.llm_stopped) == (False, True)


def test_success_resets_the_failure_counter(run, make_fake_llm, monkeypatch):
    """Checks that only failures in a row stop the run, not failures spread over many jobs."""
    # given
    monkeypatch.setattr(settings, 'MAX_LLM_FAILURES_IN_ROW', 2)
    fake_llm = make_fake_llm([llm.LlmError('x'), _answer(), llm.LlmError('x')])

    # when
    summary = run(fake_llm)

    # then
    assert len(fake_llm.prompts) == 3
    assert summary.pending_count == 2


def test_score_cap_leaves_the_other_jobs_pending(run, job_store, make_fake_llm, monkeypatch):
    """Checks that a run asks the LLM for at most the cap, to protect the shared subscription."""
    # given
    monkeypatch.setattr(settings, 'MAX_SCORES_PER_RUN', 2)
    fake_llm = make_fake_llm([_answer(), _answer()])

    # when
    summary = run(fake_llm)

    # then
    assert len(fake_llm.prompts) == 2
    assert len(summary.scored) == 2
    assert _titles(job_store.pending()) == ['Senior Backend Engineer']


def test_no_sponsorship_in_visa_location_is_rejected_not_scored(run, job_store, make_fake_llm):
    """Checks that a job refusing a visa is rejected where the profile needs a visa, but not elsewhere."""
    # given
    fake_llm = make_fake_llm(
        [
            _answer(),
            _answer(sponsorship='not_offered', sponsorship_evidence='Own our data pipelines.'),
            _answer(sponsorship='not_offered', sponsorship_evidence='We do not offer visa sponsorship.'),
        ]
    )

    # when
    summary = run(fake_llm)

    # then
    assert [scored.title for scored in summary.scored] == ['Staff Software Engineer', 'Data Engineer']
    assert summary.rejected_count == 3
    assert job_store.pending() == []


def test_clean_tailoring_is_prepared_and_all_files_are_written(run, job_store, make_fake_llm, monkeypatch):
    """Checks that a job passing both fact checks is prepared with the CV, PDF, letter and notes."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    fake_llm = make_fake_llm(
        [_answer(score=60), _answer(score=60), _answer(score=90)],
        tailoring=[_tailoring()],
        claims=[NO_UNSUPPORTED_CLAIMS],
    )

    # when
    summary = run(fake_llm)

    # then
    [prepared] = summary.prepared
    assert (prepared.score, prepared.company, prepared.title) == (90, 'Acme', 'Senior Backend Engineer')
    assert sorted(path.name for path in prepared.files_dir.iterdir()) == [
        'cover_letter.md',
        'cover_letter.pdf',
        'cv.md',
        'cv.pdf',
        'job.md',
    ]
    assert summary.manual == []
    assert job_store.ready_to_prepare(min_score=70) == []


def test_new_number_in_the_tailored_cv_sends_the_job_to_the_manual_queue(run, make_fake_llm, monkeypatch):
    """Checks that an invented number stops the job, and that files are still written for the person."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    fake_llm = make_fake_llm(
        [_answer(score=60), _answer(score=60), _answer(score=90)],
        tailoring=[_tailoring(cv_markdown=SOURCE_CV.replace('30%', '45%'))] * 2,
    )

    # when
    summary = run(fake_llm)

    # then
    assert summary.prepared == []
    [manual] = summary.manual
    assert manual.reason == 'fact check failed: 45%'
    assert len(list((settings.DATA_DIR / 'applications').glob('*/cv.md'))) == 1


def test_unknown_heading_in_the_tailored_cv_sends_the_job_to_the_manual_queue(run, make_fake_llm, monkeypatch):
    """Checks that an invented company or role section stops the job."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    fake_llm = make_fake_llm(
        [_answer(score=60), _answer(score=60), _answer(score=90)],
        tailoring=[_tailoring(cv_markdown=SOURCE_CV + '\n### Globex — CTO\n')] * 2,
    )

    # when
    summary = run(fake_llm)

    # then
    assert [manual.reason for manual in summary.manual] == ['fact check failed: ### Globex — CTO']


def test_claim_reported_by_the_llm_sends_the_job_to_the_manual_queue(run, job_store, make_fake_llm, monkeypatch):
    """Checks that a claim the LLM finds unsupported stops the job, and that it is not prepared again later."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    fake_llm = make_fake_llm(
        [_answer(score=60), _answer(score=60), _answer(score=90)],
        tailoring=[_tailoring()] * 2,
        claims=[{'unsupported_claims': ['knows Rust']}] * 2,
    )

    # when
    summary = run(fake_llm)

    # then
    assert [manual.reason for manual in summary.manual] == ['fact check failed: knows Rust']
    assert summary.prepared == []
    assert job_store.ready_to_prepare(min_score=70) == []


def test_reason_lists_only_the_first_three_problems(run, make_fake_llm, monkeypatch):
    """Checks that the manual reason stays short even when many things are wrong."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    fake_llm = make_fake_llm(
        [_answer(score=60), _answer(score=60), _answer(score=90)],
        tailoring=[_tailoring(cover_letter='Numbers 11 22 33 44 55')] * 2,
    )

    # when
    summary = run(fake_llm)

    # then
    assert [manual.reason for manual in summary.manual] == ['fact check failed: 11; 22; 33']


def test_jobs_below_the_threshold_are_not_prepared(run, make_fake_llm, monkeypatch):
    """Checks that weak matches never reach the tailoring step, which saves subscription limits."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    fake_llm = make_fake_llm([_answer(score=69), _answer(score=60), _answer(score=50)])

    # when
    summary = run(fake_llm)

    # then
    assert len(fake_llm.prompts) == 3
    assert summary.prepared == []
    assert summary.manual == []


def test_prepare_cap_keeps_the_best_jobs_and_leaves_the_others_scored(run, job_store, make_fake_llm, monkeypatch):
    """Checks that a run prepares at most the cap, best score first."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    monkeypatch.setattr(settings, 'MAX_PREPARES_PER_RUN', 1)
    fake_llm = make_fake_llm(
        [_answer(score=85), _answer(score=95), _answer(score=80)],
        tailoring=[_tailoring()],
        claims=[NO_UNSUPPORTED_CLAIMS],
    )

    # when
    summary = run(fake_llm)

    # then
    assert [(prepared.score, prepared.title) for prepared in summary.prepared] == [(95, 'Data Engineer')]
    assert _titles(job_store.ready_to_prepare(min_score=0)) == [
        'Staff Software Engineer',
        'Senior Backend Engineer',
    ]


def test_failed_tailoring_leaves_job_scored_and_it_is_prepared_on_next_run(run, make_fake_llm, monkeypatch):
    """Checks that an LLM failure does not lose a job: the next run prepares it."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    first_summary = run(
        make_fake_llm([_answer(score=60), _answer(score=60), _answer(score=90)], tailoring=[llm.LlmError('limit')])
    )

    # when
    second_summary = run(make_fake_llm([], tailoring=[_tailoring()], claims=[NO_UNSUPPORTED_CLAIMS]))

    # then
    assert first_summary.prepared == []
    assert [prepared.title for prepared in second_summary.prepared] == ['Senior Backend Engineer']


def test_failed_pdf_rendering_leaves_job_scored_and_it_is_prepared_on_next_run(run, make_fake_llm, monkeypatch):
    """Checks that a browser error while printing the CV does not crash the run or lose the job."""

    # given
    class BrokenRenderer:
        def render(self, cv_markdown, output_path):
            raise pdf.RenderError('cannot render the pdf: Error')

    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    first_summary = run(
        make_fake_llm(
            [_answer(score=60), _answer(score=60), _answer(score=90)],
            tailoring=[_tailoring()],
            claims=[NO_UNSUPPORTED_CLAIMS],
        ),
        cv_renderer=BrokenRenderer(),
    )

    # when
    second_summary = run(make_fake_llm([], tailoring=[_tailoring()], claims=[NO_UNSUPPORTED_CLAIMS]))

    # then
    assert first_summary.prepared == []
    assert [prepared.title for prepared in second_summary.prepared] == ['Senior Backend Engineer']


def test_preparing_stops_after_failures_in_a_row(run, make_fake_llm, monkeypatch):
    """Checks that a likely hit subscription limit also stops the preparing, not only the scoring."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    monkeypatch.setattr(settings, 'MAX_LLM_FAILURES_IN_ROW', 2)
    fake_llm = make_fake_llm(
        [_answer(), _answer(), _answer()], tailoring=[llm.LlmError('limit'), llm.LlmError('limit')]
    )

    # when
    summary = run(fake_llm)

    # then
    assert len(fake_llm.prompts) == 5
    assert summary.prepared == []
    assert (summary.llm_limit_reached, summary.llm_stopped) == (True, True)


def test_summary_lists_prepared_and_manual_jobs(run, make_fake_llm, monkeypatch, capsys):
    """Checks that the report shows where the files are and why a job waits for the person."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    fake_llm = make_fake_llm(
        [_answer(score=80), _answer(score=60), _answer(score=90)],
        tailoring=[_tailoring(), _tailoring(cover_letter='Numbers 11'), _tailoring(cover_letter='Numbers 11')],
        claims=[NO_UNSUPPORTED_CLAIMS],
    )

    # when
    summary = run(fake_llm)

    # then
    output = capsys.readouterr().out
    assert f'  prepared: 90 Acme / Senior Backend Engineer: {summary.prepared[0].files_dir}' in output
    assert '  manual: Globex / Staff Software Engineer: fact check failed: 11' in output


def test_profile_companies_are_saved_as_boards_and_collected(run, job_store, make_fake_llm):
    """Checks that the run keeps the profile companies in the boards table and collects from that table."""
    # when
    run(make_fake_llm([_answer()] * 3))

    # then
    assert [board.company for board in job_store.boards()] == ['Acme', 'Globex', 'Initech']


def test_discovered_board_is_collected_with_the_profile_companies(run, job_store, make_fake_llm, capsys):
    """Checks that a board found earlier is collected even if the profile does not list it."""
    # given
    job_store.add_board(
        source=models.SourceKind.LEVER, slug='initech-lever', company='Umbrella', origin=models.BoardOrigin.DISCOVERED
    )

    # when
    run(make_fake_llm([_answer()] * 5))

    # then
    assert 'Umbrella: 2 jobs, 2 new' in capsys.readouterr().out


def test_job_without_a_known_form_joins_the_manual_queue_with_its_link(
    profile, job_store, make_fake_llm, failing_form_opener, monkeypatch, tmp_path
):
    """Checks that the run summary lists what the submit step leaves to the person, with the link for the report."""
    # given
    monkeypatch.setattr(settings, 'SUBMIT_MODE', models.SubmitMode.DRY_RUN)
    job = models.Job(
        source=models.SourceKind.ARBEITNOW,
        company='Acme',
        external_id='1',
        title='Engineer',
        location='Berlin',
        description='text',
        apply_url='https://www.arbeitnow.com/jobs/1',
    )
    job_store.add(jobs=[job])
    job_store.mark_prepared(job=job, files_dir=tmp_path)
    summary = run_command.RunSummary()

    # when
    run_command.submit_jobs(
        profile=profile,
        cv_text=SOURCE_CV,
        answers_text='',
        form_answers_text='',
        job_store=job_store,
        llm_client=make_fake_llm([]),
        form_opener=failing_form_opener,
        summary=summary,
        deadline=run_deadline.RunDeadline(seconds=3600),
    )

    # then
    assert [(item.company, item.reason, item.apply_url) for item in summary.manual] == [
        ('Acme', 'apply on the site', 'https://www.arbeitnow.com/jobs/1')
    ]
    assert [item.status for item in summary.applications] == [models.ApplicationStatus.MANUAL]



def test_board_that_fails_in_an_unexpected_way_does_not_stop_the_other_boards(job_store, profile, make_client, caplog):
    """Checks that any error of one board is logged by class only and the other boards are still collected."""
    # given
    for slug, company in (('malformed', 'Umbrella'), ('acme', 'Acme')):
        job_store.add_board(
            source=models.SourceKind.GREENHOUSE, slug=slug, company=company, origin=models.BoardOrigin.DISCOVERED
        )
    good_client = make_client()

    def handler(request: httpx.Request) -> httpx.Response:
        if 'malformed' in request.url.path:
            return httpx.Response(200, json={'jobs': 5})
        return good_client.get(request.url)

    client = httpx.Client(transport=httpx.MockTransport(handler))

    # when
    new_count = run_command.collect_all(profile=profile, job_store=job_store, client=client)

    # then
    assert new_count == 3
    assert 'collect failed company=Umbrella error=TypeError' in caplog.text


def test_expired_deadline_stops_scoring_and_leaves_the_jobs_pending(job_store, profile, make_client, make_fake_llm, fake_renderer, failing_form_opener, tmp_path, monkeypatch):
    """Checks that a late run makes no new LLM call and keeps the jobs for the next run."""
    # given
    monkeypatch.setattr(settings, 'DATA_DIR', tmp_path / 'data')
    fake_llm = make_fake_llm([])
    summary = run_command.RunSummary()

    # when
    run_command.run(
        profile=profile,
        cv_text=SOURCE_CV,
        answers_text='',
        form_answers_text='',
        job_store=job_store,
        client=make_client(failing_slugs=('broken',)),
        llm_client=fake_llm,
        score_llm_client=fake_llm,
        cv_renderer=fake_renderer,
        letter_renderer=fake_renderer,
        form_opener=failing_form_opener,
        sleep=lambda seconds: None,
        summary=summary,
        deadline=run_deadline.RunDeadline(seconds=0),
    )

    # then
    assert fake_llm.prompts == []
    assert summary.scored == []
    assert len(job_store.pending()) == 3


def _application(company: str, status: models.ApplicationStatus) -> models.Application:
    return models.Application(
        job_key=f'greenhouse:{company}:old',
        company=company,
        title='Old job',
        source=models.SourceKind.GREENHOUSE,
        apply_url='https://example.com',
        mode=models.ApplicationMode.AUTO,
        status=status,
        attempted_at=datetime.datetime.now(tz=datetime.timezone.utc) - datetime.timedelta(days=3),
    )


def _job(company: str, external_id: str) -> models.Job:
    return models.Job(
        source=models.SourceKind.GREENHOUSE,
        company=company,
        external_id=external_id,
        title=f'Job {external_id}',
        location='Berlin',
        description='text',
        apply_url=f'https://example.com/{external_id}',
    )


def test_company_in_cooldown_is_not_scored_and_its_jobs_stay_pending(run, job_store, make_fake_llm, capsys):
    """Checks that no LLM call is spent on a company that cannot get an application now."""
    # given
    job_store.save_application(application=_application(company=' ACME', status=models.ApplicationStatus.SENT))
    fake_llm = make_fake_llm([_answer()])

    # when
    summary = run(fake_llm)

    # then
    assert [scored.company for scored in summary.scored] == ['Globex']
    assert len(fake_llm.prompts) == 1
    assert summary.pending_count == 2
    assert 'Companies: scored 1, prepared 0, filled or sent 0' in capsys.readouterr().out


def test_filled_form_puts_a_company_in_cooldown_only_in_dry_run(run, job_store, make_fake_llm, monkeypatch):
    """Checks that dry runs spread over companies through their filled forms, while real modes ignore them."""
    # given
    job_store.save_application(application=_application(company='Acme', status=models.ApplicationStatus.FILLED))
    monkeypatch.setattr(settings, 'SUBMIT_MODE', models.SubmitMode.DRY_RUN)
    dry_run_summary = run(make_fake_llm([_answer()]))
    monkeypatch.setattr(settings, 'SUBMIT_MODE', models.SubmitMode.AUTO)

    # when
    auto_summary = run(make_fake_llm([_answer(), _answer()]))

    # then
    assert [scored.company for scored in dry_run_summary.scored] == ['Globex']
    assert sorted(scored.company for scored in auto_summary.scored) == ['Acme', 'Acme']


def test_company_in_cooldown_is_not_prepared(run, job_store, make_fake_llm, monkeypatch):
    """Checks that a scored job of a company that got an application meanwhile waits."""
    # given
    run(make_fake_llm([_answer(score=80)] * 3))
    job_store.save_application(application=_application(company='Acme', status=models.ApplicationStatus.UNCONFIRMED))
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)

    # when
    summary = run(make_fake_llm([], tailoring=[_tailoring()], claims=[NO_UNSUPPORTED_CLAIMS]))

    # then
    assert [prepared.company for prepared in summary.prepared] == ['Globex']


def test_only_the_best_scored_job_of_a_company_is_prepared_in_a_run(run, job_store, make_fake_llm, monkeypatch):
    """Checks that one company gets one tailored application per run and its other jobs wait."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    fake_llm = make_fake_llm(
        [_answer(score=80), _answer(score=85), _answer(score=90)],
        tailoring=[_tailoring(), _tailoring()],
        claims=[NO_UNSUPPORTED_CLAIMS, NO_UNSUPPORTED_CLAIMS],
    )

    # when
    summary = run(fake_llm)

    # then
    assert [(prepared.company, prepared.score) for prepared in summary.prepared] == [('Acme', 90), ('Globex', 80)]
    assert _titles(job_store.ready_to_prepare(min_score=0)) == ['Data Engineer']
    assert summary.prepared_company_count == 2


def test_scoring_takes_the_newest_job_of_each_company_in_turns():
    """Checks the order that lets the per-run score cap reach as many companies as possible."""
    # given
    jobs = [_job('Acme', '1'), _job('Globex', '2'), _job('acme ', '3'), _job('ACME', '4')]

    # when
    ordered = run_command.spread_over_companies(jobs=jobs)

    # then
    assert [job.external_id for job in ordered] == ['4', '2', '3', '1']


def test_score_cap_covers_as_many_companies_as_possible(run, make_fake_llm, monkeypatch):
    """Checks that a small score cap does not spend all calls on the jobs of one company."""
    # given
    monkeypatch.setattr(settings, 'MAX_SCORES_PER_RUN', 2)

    # when
    summary = run(make_fake_llm([_answer(), _answer()]))

    # then
    assert summary.scored_company_count == 2


@pytest.mark.parametrize(('auto_source', 'expected_company'), [('greenhouse', 'Acme'), ('ashby', 'Globex')])
def test_score_cap_goes_first_to_jobs_whose_form_the_server_sends(
    auto_source, expected_company, run, make_fake_llm, monkeypatch
):
    """Checks that a small score cap is spent on forms the server can send, because only they become sends."""
    # given
    monkeypatch.setattr(settings, 'MAX_SCORES_PER_RUN', 1)
    monkeypatch.setattr(settings, 'AUTO_SUBMIT_SOURCES', [auto_source])

    # when
    summary = run(make_fake_llm([_answer()]))

    # then
    assert [scored.company for scored in summary.scored] == [expected_company]


def test_captcha_form_is_scored_before_a_job_without_a_known_form(monkeypatch, make_profile):
    """Checks that a job the person can send in one click comes before a job that has no form we know."""
    # given
    monkeypatch.setattr(settings, 'AUTO_SUBMIT_SOURCES', ['greenhouse'])
    jobs = [_job('Initech', '1'), _job('Globex', '2'), _job('Acme', '3')]
    jobs[0].source = models.SourceKind.LINKEDIN
    jobs[1].source = models.SourceKind.ASHBY
    profile = make_profile()

    # when
    ordered = sorted(jobs, key=lambda job: run_command.scoring_rank(job=job, profile=profile))

    # then
    assert [job.company for job in ordered] == ['Acme', 'Globex', 'Initech']


def test_job_with_a_form_in_a_priority_location_is_scored_before_the_server_forms_of_other_places(
    monkeypatch, make_profile
):
    """Checks that the score cap goes first to the places the person wants most, but never to a job with no known form."""
    # given
    monkeypatch.setattr(settings, 'AUTO_SUBMIT_SOURCES', ['greenhouse'])
    jobs = [_job('Initech', '1'), _job('Globex', '2'), _job('Acme', '3')]
    jobs[0].location = 'Amsterdam'
    jobs[0].source = models.SourceKind.LINKEDIN
    jobs[1].location = 'London'
    jobs[2].location = 'Amsterdam'
    jobs[2].source = models.SourceKind.ASHBY
    profile = make_profile(
        locations=[models.Location(country='Netherlands', aliases=['Amsterdam'], priority=True), models.Location(city='London')]
    )

    # when
    ordered = sorted(jobs, key=lambda job: run_command.scoring_rank(job=job, profile=profile))

    # then
    assert [job.company for job in ordered] == ['Acme', 'Globex', 'Initech']


def test_scoring_uses_its_own_llm_and_the_other_steps_use_the_main_one(run, make_fake_llm, monkeypatch):
    """Checks that the cheap model only scores, while tailoring and the fact check use the main one."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    score_llm = make_fake_llm([_answer(score=90), _answer(score=60), _answer(score=60)])
    main_llm = make_fake_llm([], tailoring=[_tailoring()], claims=[NO_UNSUPPORTED_CLAIMS])

    # when
    summary = run(main_llm, score_llm=score_llm)

    # then
    assert len(score_llm.prompts) == 3
    assert len(main_llm.prompts) == 2
    assert len(summary.prepared) == 1


def test_job_of_an_applied_vacancy_is_not_prepared(run, job_store, make_fake_llm, monkeypatch):
    """Checks that no tailoring is spent on a vacancy that already has an application under another key."""
    # given
    run(make_fake_llm([_answer(score=80)] * 3))
    [globex_job] = [job for job in job_store.ready_to_prepare(min_score=0) if job.company == 'Globex']
    other_application = _application(company='Old name', status=models.ApplicationStatus.FILLED)
    other_application.apply_url = globex_job.apply_url + '/?ref=1#apply'
    job_store.save_application(application=other_application)
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)

    # when
    summary = run(make_fake_llm([], tailoring=[_tailoring()], claims=[NO_UNSUPPORTED_CLAIMS]))

    # then
    assert [prepared.company for prepared in summary.prepared] == ['Acme']


EMPTY_PROFILE = models.Profile(roles=[], levels=[], locations=[], excluded_companies=[], target_companies=[])


def _prepare(job_store, llm_client, fake_renderer, summary, deadline_seconds: int = 3600) -> None:
    run_command.prepare_jobs(
        profile=EMPTY_PROFILE,
        cv_text=SOURCE_CV,
        answers_text='',
        job_store=job_store,
        llm_client=llm_client,
        cv_renderer=fake_renderer,
        letter_renderer=fake_renderer,
        summary=summary,
        failures_in_row=0,
        deadline=run_deadline.RunDeadline(seconds=deadline_seconds),
    )


def test_job_without_a_known_form_is_not_tailored_and_goes_to_the_manual_queue(
    job_store, make_fake_llm, fake_renderer, monkeypatch
):
    """Checks that no LLM work is spent on a job that cannot be sent; the fake LLM fails if it is called."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    job = models.Job(
        source=models.SourceKind.ARBEITNOW,
        company='Acme',
        external_id='1',
        title='Engineer',
        location='Berlin',
        description='text',
        apply_url='https://www.arbeitnow.com/jobs/1',
    )
    job_store.add(jobs=[job])
    job_store.mark_scored(job=job, score=90, reason='ok')
    fake_llm = make_fake_llm([])
    summary = run_command.RunSummary()

    # when
    _prepare(job_store=job_store, llm_client=fake_llm, fake_renderer=fake_renderer, summary=summary)

    # then
    assert fake_llm.prompts == []
    assert [(item.company, item.reason, item.apply_url) for item in summary.unsupported] == [
        ('Acme', 'apply on the site', 'https://www.arbeitnow.com/jobs/1')
    ]
    assert job_store.ready_to_prepare(min_score=0) == []
    assert summary.prepared == []
    assert summary.manual == []


def test_failed_fact_check_gets_one_more_tailoring_with_the_problems_and_a_clean_second_try_is_prepared(
    run, make_fake_llm, monkeypatch
):
    """Checks that the model is told what was wrong and that a fixed second output is prepared, not sent to the person."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    fake_llm = make_fake_llm(
        [_answer(score=60), _answer(score=60), _answer(score=90)],
        tailoring=[_tailoring(cv_markdown=SOURCE_CV.replace('30%', '45%')), _tailoring()],
        claims=[NO_UNSUPPORTED_CLAIMS],
    )

    # when
    summary = run(fake_llm)

    # then
    assert [prepared.company for prepared in summary.prepared] == ['Acme']
    assert summary.manual == []
    tailoring_prompts = [prompt for prompt in fake_llm.prompts if 'You tailor a candidate' in prompt]
    assert len(tailoring_prompts) == 2
    assert 'Fix these problems; do not add any fact that is not in the CV or the saved answers:\n- 45%' in tailoring_prompts[1]
    assert 'Fix these problems' not in tailoring_prompts[0]


def test_two_failed_fact_checks_send_the_job_to_the_manual_queue_with_the_second_problems(
    run, make_fake_llm, monkeypatch
):
    """Checks that only a second failure reaches the person, and that the reason is from the last attempt."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    fake_llm = make_fake_llm(
        [_answer(score=60), _answer(score=60), _answer(score=90)],
        tailoring=[
            _tailoring(cv_markdown=SOURCE_CV.replace('30%', '45%')),
            _tailoring(cv_markdown=SOURCE_CV.replace('30%', '55%')),
        ],
    )

    # when
    summary = run(fake_llm)

    # then
    assert summary.prepared == []
    assert [manual.reason for manual in summary.manual] == ['fact check failed: 55%']


def test_expired_deadline_stops_the_tailoring_retry_and_the_job_stays_scored(
    job_store, make_fake_llm, fake_renderer, monkeypatch
):
    """Checks that the retry counts toward the run deadline: no new LLM call after it."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    monkeypatch.setattr(settings, 'AUTO_SUBMIT_SOURCES', ['ashby'])
    job = models.Job(
        source=models.SourceKind.ASHBY,
        company='Acme',
        external_id='1',
        title='Engineer',
        location='Berlin',
        description='text',
        apply_url='https://jobs.ashbyhq.com/acme/1',
    )
    job_store.add(jobs=[job])
    job_store.mark_scored(job=job, score=90, reason='ok')
    fake_llm = make_fake_llm([], tailoring=[_tailoring(cv_markdown=SOURCE_CV.replace('30%', '45%'))])
    ticks = iter([0.0, 0.0, 100.0, 100.0, 100.0])
    deadline = run_deadline.RunDeadline(seconds=10, clock=lambda: next(ticks))
    summary = run_command.RunSummary()

    # when
    run_command.prepare_jobs(
        profile=EMPTY_PROFILE,
        cv_text=SOURCE_CV,
        answers_text='',
        job_store=job_store,
        llm_client=fake_llm,
        cv_renderer=fake_renderer,
        letter_renderer=fake_renderer,
        summary=summary,
        failures_in_row=0,
        deadline=deadline,
    )

    # then
    assert len(fake_llm.prompts) == 1
    assert summary.manual == []
    assert [item.title for item in job_store.ready_to_prepare(min_score=0)] == ['Engineer']


def test_greenhouse_job_without_a_board_takes_the_board_of_its_company_and_is_prepared(
    job_store, make_fake_llm, fake_renderer, monkeypatch, tmp_path
):
    """Checks that an old job with a company-site link is not sent to the person: its board gives the embedded form."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    monkeypatch.setattr(settings, 'DATA_DIR', tmp_path / 'data')
    job = models.Job(
        source=models.SourceKind.GREENHOUSE,
        company='Nebius',
        external_id='4900852101',
        title='Engineer',
        location='Berlin',
        description='text',
        apply_url='https://nebius.com/careers/vacancy?gh_jid=4900852101',
    )
    job_store.add(jobs=[job])
    job_store.mark_scored(job=job, score=90, reason='ok')
    job_store.add_board(
        source=models.SourceKind.GREENHOUSE, slug='nebius', company='NEBIUS', origin=models.BoardOrigin.DISCOVERED
    )
    fake_llm = make_fake_llm([], tailoring=[_tailoring()], claims=[NO_UNSUPPORTED_CLAIMS])
    summary = run_command.RunSummary()

    # when
    _prepare(job_store=job_store, llm_client=fake_llm, fake_renderer=fake_renderer, summary=summary)

    # then
    assert summary.unsupported == []
    assert [item.company for item in summary.prepared] == ['Nebius']
    [stored] = job_store.with_status(statuses=[models.JobStatus.PREPARED])
    assert (stored.ats_board_slug, stored.ats_board_region) == ('nebius', 'us')


def test_greenhouse_job_without_a_board_and_without_a_known_company_board_is_not_supported(
    job_store, make_fake_llm, fake_renderer
):
    """Checks that the lookup does not invent a board: a company the boards table lacks stays unsupported."""
    # given
    job = models.Job(
        source=models.SourceKind.GREENHOUSE,
        company='Nebius',
        external_id='1',
        title='Engineer',
        location='Berlin',
        description='text',
        apply_url='https://nebius.com/careers/vacancy?gh_jid=1',
    )
    job_store.add(jobs=[job])
    job_store.mark_scored(job=job, score=90, reason='ok')
    summary = run_command.RunSummary()

    # when
    _prepare(job_store=job_store, llm_client=make_fake_llm([]), fake_renderer=fake_renderer, summary=summary)

    # then
    assert [item.company for item in summary.unsupported] == ['Nebius']


def _add_scored_job(job_store, company: str, source: models.SourceKind, score: int, external_id: str = '1') -> models.Job:
    hosts = {
        models.SourceKind.ASHBY: f'https://jobs.ashbyhq.com/{company.lower()}/{external_id}',
        models.SourceKind.LEVER: f'https://jobs.lever.co/{company.lower()}/{external_id}',
        models.SourceKind.GREENHOUSE: f'https://job-boards.greenhouse.io/{company.lower()}/jobs/{external_id}',
        models.SourceKind.FACTORIAL: f'https://{company.lower()}.factorialhr.com/job_posting/{external_id}',
    }
    job = models.Job(
        source=source,
        company=company,
        external_id=external_id,
        title=f'Engineer {external_id}',
        location='Berlin',
        description='text',
        apply_url=hosts[source],
    )
    job_store.add(jobs=[job])
    job_store.mark_scored(job=job, score=score, reason='ok')
    return job


@pytest.fixture
def captcha_sources(monkeypatch):
    """Make the server send only Greenhouse, so Ashby and Lever are captcha sources, and set a low score threshold."""
    monkeypatch.setattr(settings, 'SUBMIT_MODE', models.SubmitMode.DRY_RUN)
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    monkeypatch.setattr(settings, 'AUTO_SUBMIT_SOURCES', ['greenhouse'])


@pytest.fixture
def hand_over(profile, job_store, make_fake_llm, fake_renderer, failing_form_opener):
    """Run the hand-over step; by default the LLM fails on any call and no form may be opened."""

    def _hand_over(summary, llm_client=None, form_opener=None, failures_in_row=0) -> int:
        return run_command.hand_over_captcha_jobs(
            profile=profile,
            cv_text=SOURCE_CV,
            answers_text='',
            form_answers_text='',
            job_store=job_store,
            llm_client=llm_client or make_fake_llm([]),
            cv_renderer=fake_renderer,
            letter_renderer=fake_renderer,
            form_opener=form_opener or failing_form_opener,
            summary=summary,
            failures_in_row=failures_in_row,
            deadline=run_deadline.RunDeadline(seconds=3600),
        )

    return _hand_over


def test_job_of_a_captcha_source_is_handed_over_with_no_llm_work_and_no_files(
    job_store, make_fake_llm, fake_renderer, captcha_sources, hand_over
):
    """Checks that a known captcha form is not tailored: the fake LLM fails on any call, and the job waits for the person."""
    # given
    _add_scored_job(job_store, company='Globex', source=models.SourceKind.ASHBY, score=90)
    summary = run_command.RunSummary()

    # when
    hand_over(summary=summary)
    _prepare(job_store=job_store, llm_client=make_fake_llm([]), fake_renderer=fake_renderer, summary=summary)

    # then
    assert [(item.company, item.reason) for item in summary.hand_overs] == [('Globex', submit_command.CAPTCHA_REASON)]
    assert summary.prepared == []
    [application] = job_store.applications()
    assert (application.status, application.reason) == (models.ApplicationStatus.MANUAL, submit_command.CAPTCHA_REASON)
    assert submit_command.assist_jobs(job_store=job_store) == []


def test_hand_overs_do_not_use_the_prepare_slots(
    job_store, make_fake_llm, fake_renderer, captcha_sources, monkeypatch, tmp_path, hand_over
):
    """Checks that with one prepare slot a job the server can send is still prepared next to a hand-over."""
    # given
    monkeypatch.setattr(settings, 'MAX_PREPARES_PER_RUN', 1)
    monkeypatch.setattr(settings, 'DATA_DIR', tmp_path / 'data')
    _add_scored_job(job_store, company='Globex', source=models.SourceKind.ASHBY, score=95)
    _add_scored_job(job_store, company='Acme', source=models.SourceKind.GREENHOUSE, score=80)
    llm_client = make_fake_llm([], tailoring=[_tailoring()], claims=[NO_UNSUPPORTED_CLAIMS])
    summary = run_command.RunSummary()

    # when
    hand_over(summary=summary)
    _prepare(job_store=job_store, llm_client=llm_client, fake_renderer=fake_renderer, summary=summary)

    # then
    assert [item.company for item in summary.hand_overs] == ['Globex']
    assert [item.company for item in summary.prepared] == ['Acme']


def test_hand_overs_are_capped_best_score_first_with_one_per_company(job_store, captcha_sources, monkeypatch, hand_over):
    """Checks the cap per run, the best jobs first and a single hand-over for a company, so the person is not flooded."""
    # given
    monkeypatch.setattr(settings, 'MAX_HAND_OVERS_PER_RUN', 2)
    _add_scored_job(job_store, company='Globex', source=models.SourceKind.ASHBY, score=80, external_id='1')
    _add_scored_job(job_store, company='Globex', source=models.SourceKind.LEVER, score=85, external_id='2')
    _add_scored_job(job_store, company='Initech', source=models.SourceKind.ASHBY, score=75)
    _add_scored_job(job_store, company='Umbrella', source=models.SourceKind.ASHBY, score=99)
    _add_scored_job(job_store, company='Hooli', source=models.SourceKind.ASHBY, score=60)
    summary = run_command.RunSummary()

    # when
    hand_over(summary=summary)

    # then
    assert [item.company for item in summary.hand_overs] == ['Umbrella', 'Globex']
    assert {job.company for job in job_store.ready_to_prepare(min_score=0)} == {'Globex', 'Initech', 'Hooli'}


def test_hand_over_waits_while_the_company_is_in_cooldown(job_store, captcha_sources, hand_over):
    """Checks that a hand-over follows the company cooldown like a sent form."""
    # given
    job_store.save_application(application=_application(company='Globex', status=models.ApplicationStatus.SENT))
    _add_scored_job(job_store, company='Globex', source=models.SourceKind.ASHBY, score=90)
    summary = run_command.RunSummary()

    # when
    hand_over(summary=summary)

    # then
    assert summary.hand_overs == []
    assert [job.company for job in job_store.ready_to_prepare(min_score=0)] == ['Globex']


def test_no_job_is_handed_over_when_submitting_is_off(job_store, captcha_sources, monkeypatch, hand_over):
    """Checks that the off mode leaves a captcha job scored, as the submit stage did."""
    # given
    monkeypatch.setattr(settings, 'SUBMIT_MODE', models.SubmitMode.OFF)
    _add_scored_job(job_store, company='Globex', source=models.SourceKind.ASHBY, score=90)
    summary = run_command.RunSummary()

    # when
    hand_over(summary=summary)

    # then
    assert (summary.hand_overs, job_store.applications()) == ([], [])


def test_job_of_a_form_source_that_is_not_a_captcha_source_is_not_handed_over(
    job_store, captcha_sources, hand_over
):
    """Checks that a source not turned on yet waits, because the extension does not run on its form pages."""
    # given
    factorial_job = _add_scored_job(job_store, company='Globex', source=models.SourceKind.FACTORIAL, score=90)
    _add_scored_job(job_store, company='Acme', source=models.SourceKind.ASHBY, score=90)
    summary = run_command.RunSummary()

    # when
    hand_over(summary=summary)

    # then
    assert [item.company for item in summary.hand_overs] == ['Acme']
    assert [job.key for job in job_store.ready_to_prepare(min_score=0)] == [factorial_job.key]


def test_job_below_the_score_threshold_is_not_handed_over(job_store, captcha_sources, hand_over):
    """Checks that a weak match of a captcha source is not given to the person."""
    # given
    _add_scored_job(job_store, company='Globex', source=models.SourceKind.ASHBY, score=60)
    summary = run_command.RunSummary()

    # when
    hand_over(summary=summary)

    # then
    assert summary.hand_overs == []


PHONE_BASE_URL = 'https://example.org/apply'
FORM_FIELDS = [
    form_reader.FormField(field_id='f0', label='First name', kind=form_reader.FieldKind.TEXT, required=True),
    form_reader.FormField(field_id='f1', label='Resume', kind=form_reader.FieldKind.FILE, required=True),
]
FORM_PLAN_ANSWER = {
    'actions': [
        {'field_id': 'f0', 'action': 'fill', 'value': 'Jane'},
        {'field_id': 'f1', 'action': 'upload_cv', 'value': ''},
    ],
    'unanswerable_required': [],
}


class NightLlm:
    """Answer tailoring, claim checks and the form plan by schema; remember which kinds were asked."""

    def __init__(self, plan_answer: dict | None = None, tailoring_error: llm.LlmError | None = None):
        self._plan_answer = plan_answer or FORM_PLAN_ANSWER
        self._tailoring_error = tailoring_error
        self.asked: list[str] = []

    def ask_json(self, prompt: str, schema: dict) -> dict:
        if 'cv_markdown' in schema['properties']:
            self.asked.append('tailoring')
            if self._tailoring_error is not None:
                raise self._tailoring_error
            return _tailoring()
        if 'unsupported_claims' in schema['properties']:
            self.asked.append('claims')
            return NO_UNSUPPORTED_CLAIMS
        self.asked.append('plan')
        return self._plan_answer


class PlanOnlySession:
    """A form that can be read and nothing else: a fill, a captcha check or a click fails the test."""

    def read_fields(self) -> list[form_reader.FormField]:
        return FORM_FIELDS

    def dismiss_cookie_banner(self) -> None:
        pass

    def fill(self, plan, cv_path, cover_letter_path) -> None:
        raise AssertionError('the night plan must not fill the form')

    def has_captcha(self) -> bool:
        raise AssertionError('the night plan must not look for a captcha')

    def submit(self, assisted: bool = False):
        raise AssertionError('the night plan must not click')


class PlanOnlyOpener:
    def __init__(self) -> None:
        self.urls: list[str] = []

    @contextlib.contextmanager
    def open_form(self, url: str):
        self.urls.append(url)
        yield PlanOnlySession()


@pytest.fixture
def phone_flow(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, 'PHONE_ASSIST_BASE_URL', PHONE_BASE_URL)
    monkeypatch.setattr(settings, 'PHONE_ASSIST_SECRET', 'top-secret')
    monkeypatch.setattr(settings, 'DATA_DIR', tmp_path / 'data')


def test_captcha_job_is_prepared_planned_and_handed_over_with_a_phone_link_when_the_phone_flow_is_on(
    job_store, captcha_sources, phone_flow, hand_over
):
    """Checks the night work: files and a saved plan exist, no fill happens, and the report gets the phone link."""
    # given
    job = _add_scored_job(job_store, company='Globex', source=models.SourceKind.ASHBY, score=90)
    night_llm = NightLlm()
    opener = PlanOnlyOpener()
    summary = run_command.RunSummary()

    # when
    hand_over(summary=summary, llm_client=night_llm, form_opener=opener)

    # then
    [hand_over_job] = summary.hand_overs
    assert hand_over_job.signed_link == phone_link.link_for(job_key=job.key)
    assert hand_over_job.signed_link.startswith(f'{PHONE_BASE_URL}/')
    assert night_llm.asked == ['tailoring', 'claims', 'plan', 'claims']
    assert opener.urls == [ats_forms.form_url(job=job)]
    files_dir = applications.files_dir(job_key=job.key)
    assert [action.field_id for action in applications.load_form_plan(job_dir=files_dir).actions] == ['f0', 'f1']
    assert [item.company for item in summary.prepared] == ['Globex']
    assert [item.job_key for item in job_store.applications()] == [job.key]
    assert [found.key for found in submit_command.assist_jobs(job_store=job_store)] == [job.key]


def test_phone_flow_off_hands_over_with_no_llm_work_and_no_phone_link(job_store, captcha_sources, hand_over):
    """Checks that without the phone setup nothing is prepared, planned or linked."""
    # given
    job = _add_scored_job(job_store, company='Globex', source=models.SourceKind.ASHBY, score=90)
    summary = run_command.RunSummary()

    # when
    hand_over(summary=summary)

    # then
    assert [item.signed_link for item in summary.hand_overs] == [None]
    assert not applications.files_dir(job_key=job.key).exists()


def test_form_that_cannot_be_planned_goes_to_needs_a_look_and_is_not_handed_over(
    job_store, captcha_sources, phone_flow, hand_over
):
    """Checks that a required question with no answer is found at night, so the person is not sent to a form that fails."""
    # given
    _add_scored_job(job_store, company='Globex', source=models.SourceKind.ASHBY, score=90)
    unanswerable = {**FORM_PLAN_ANSWER, 'unanswerable_required': ['Visa status']}
    summary = run_command.RunSummary()

    # when
    hand_over(summary=summary, llm_client=NightLlm(plan_answer=unanswerable), form_opener=PlanOnlyOpener())

    # then
    assert summary.hand_overs == []
    assert [(item.company, item.reason) for item in summary.manual] == [('Globex', 'no answer for: Visa status')]
    [application] = job_store.applications()
    assert (application.status, application.reason) == (models.ApplicationStatus.MANUAL, 'no answer for: Visa status')
    assert submit_command.assist_jobs(job_store=job_store) == []


def test_cap_counts_the_jobs_tried_so_a_failed_one_uses_a_slot(job_store, captcha_sources, phone_flow, hand_over, monkeypatch):
    """Checks that the night preparation is limited by the jobs tried, because each one costs LLM calls."""
    # given
    monkeypatch.setattr(settings, 'MAX_HAND_OVERS_PER_RUN', 1)
    _add_scored_job(job_store, company='Globex', source=models.SourceKind.ASHBY, score=95)
    _add_scored_job(job_store, company='Umbrella', source=models.SourceKind.ASHBY, score=90)
    unanswerable = {**FORM_PLAN_ANSWER, 'unanswerable_required': ['Visa status']}
    summary = run_command.RunSummary()

    # when
    hand_over(summary=summary, llm_client=NightLlm(plan_answer=unanswerable), form_opener=PlanOnlyOpener())

    # then
    assert [item.company for item in summary.manual] == ['Globex']
    assert summary.hand_overs == []
    assert [job.company for job in job_store.ready_to_prepare(min_score=0)] == ['Umbrella']


def test_failed_tailoring_leaves_the_captcha_job_scored_and_counts_as_an_llm_failure(
    job_store, captcha_sources, phone_flow, hand_over
):
    """Checks that an LLM limit during the night preparation stops the run's LLM work like in the prepare stage."""
    # given
    _add_scored_job(job_store, company='Globex', source=models.SourceKind.ASHBY, score=90)
    summary = run_command.RunSummary()
    night_llm = NightLlm(tailoring_error=llm.LlmError('usage limit reached'))

    # when
    failures_in_row = hand_over(summary=summary, llm_client=night_llm, form_opener=PlanOnlyOpener())

    # then
    assert (failures_in_row, summary.llm_limit_reached, summary.hand_overs) == (1, True, [])
    assert [job.company for job in job_store.ready_to_prepare(min_score=0)] == ['Globex']


def _submit_prepared_captcha_job(job_store, profile, make_fake_llm, failing_form_opener, saved_file_names):
    job = _add_scored_job(job_store, company='Globex', source=models.SourceKind.ASHBY, score=90)
    files_dir = applications.files_dir(job_key=job.key)
    files_dir.mkdir(parents=True)
    for name in saved_file_names:
        (files_dir / name).write_text('saved', encoding='utf-8')
    job_store.mark_prepared(job=job, files_dir=files_dir)
    summary = run_command.RunSummary()
    run_command.submit_jobs(
        profile=profile,
        cv_text=SOURCE_CV,
        answers_text='',
        form_answers_text='',
        job_store=job_store,
        llm_client=make_fake_llm([]),
        form_opener=failing_form_opener,
        summary=summary,
        deadline=run_deadline.RunDeadline(seconds=3600),
    )
    return job, summary


def test_hand_over_of_a_job_prepared_earlier_gets_the_phone_link_when_its_autofill_data_is_saved(
    job_store, captcha_sources, phone_flow, make_fake_llm, failing_form_opener, profile
):
    """Checks that an old prepared captcha job gets the phone link when its plan, fields and CV are saved."""
    # given
    saved_file_names = [applications.FORM_PLAN_NAME, applications.FORM_FIELDS_NAME, applications.CV_PDF_NAME]

    # when
    job, summary = _submit_prepared_captcha_job(
        job_store, profile, make_fake_llm, failing_form_opener, saved_file_names=saved_file_names
    )

    # then
    assert [item.signed_link for item in summary.hand_overs] == [phone_link.link_for(job_key=job.key)]


def test_hand_over_of_a_job_prepared_earlier_gets_no_phone_link_when_its_plan_is_missing(
    job_store, captcha_sources, phone_flow, make_fake_llm, failing_form_opener, profile
):
    """Checks that no link is given when the fill data would answer not found, as after a failed planning."""
    # given
    saved_file_names = [applications.COVER_LETTER_NAME, applications.FORM_FIELDS_NAME, applications.CV_PDF_NAME]

    # when
    _, summary = _submit_prepared_captcha_job(
        job_store, profile, make_fake_llm, failing_form_opener, saved_file_names=saved_file_names
    )

    # then
    assert [item.signed_link for item in summary.hand_overs] == [None]


def test_clean_up_returns_a_prepared_job_without_files_to_scored_and_keeps_one_with_files(job_store, tmp_path, monkeypatch):
    """Checks that deleting old files cannot leave a prepared job that the submit stage cannot fill."""
    # given
    monkeypatch.setattr(settings, 'DATA_DIR', tmp_path / 'data')
    lost = _add_scored_job(job_store, company='Globex', source=models.SourceKind.GREENHOUSE, score=90, external_id='1')
    kept = _add_scored_job(job_store, company='Acme', source=models.SourceKind.GREENHOUSE, score=90, external_id='2')
    for job in (lost, kept):
        job_store.mark_prepared(job=job, files_dir=applications.files_dir(job_key=job.key))
    kept_dir = applications.files_dir(job_key=kept.key)
    kept_dir.mkdir(parents=True)
    (kept_dir / 'cv.pdf').write_bytes(b'pdf')

    # when
    run_command.clean_up(job_store=job_store)

    # then
    assert [job.key for job in job_store.with_status(statuses=[models.JobStatus.SCORED])] == [lost.key]
    assert [job.key for job in job_store.with_status(statuses=[models.JobStatus.PREPARED])] == [kept.key]


def test_run_cleans_up_before_collecting(run, job_store, make_fake_llm, tmp_path, monkeypatch):
    """Checks that an old files folder is gone after a run, so an old hand-over leaves the assist list."""
    # given
    monkeypatch.setattr(settings, 'FILES_RETENTION_DAYS', 1)
    old_dir = tmp_path / 'data' / 'applications' / 'ashby-old-1'
    old_dir.mkdir(parents=True)
    cv = old_dir / 'cv.pdf'
    cv.write_bytes(b'pdf')
    old = (datetime.datetime.now(tz=datetime.timezone.utc) - datetime.timedelta(days=2)).timestamp()
    os.utime(cv, (old, old))

    # when
    run(make_fake_llm([_answer(score=10)] * 3))

    # then
    assert not old_dir.exists()


def test_jobs_in_a_priority_location_are_listed_first_and_the_score_orders_each_group(job_store, make_profile):
    """Checks that a lower score in a priority location wins over a higher score elsewhere, and the score orders inside each group."""
    # given
    profile = make_profile(locations=[models.Location(country='Spain', priority=True), models.Location(country='Germany')])
    for company, location, score in [('Acme', 'Berlin, Germany', 95), ('Globex', 'Madrid, Spain', 75), ('Initech', 'Berlin, Germany', 85), ('Hooli', 'Spain', 80)]:
        job = models.Job(
            source=models.SourceKind.GREENHOUSE,
            company=company,
            external_id='1',
            title='Engineer',
            location=location,
            description='text',
            apply_url=f'https://job-boards.greenhouse.io/{company.lower()}/jobs/1',
        )
        job_store.add(jobs=[job])
        job_store.mark_scored(job=job, score=score, reason='ok')

    # when
    jobs = run_command.ready_form_jobs(job_store=job_store, summary=run_command.RunSummary(), profile=profile)

    # then
    assert [job.company for job in jobs] == ['Hooli', 'Globex', 'Acme', 'Initech']


def _size_answer(**employees_by_company: int | None) -> dict:
    return {
        'companies': [
            {'name': name, 'employees': employees, 'evidence': 'known'}
            for name, employees in employees_by_company.items()
        ]
    }


def _check_company_sizes(job_store, make_profile, fake_llm, min_employees: int | None = 150) -> run_command.RunSummary:
    summary = run_command.RunSummary()
    run_command.check_company_sizes(
        profile=make_profile(min_company_employees=min_employees),
        job_store=job_store,
        llm_client=fake_llm,
        summary=summary,
        deadline=run_deadline.RunDeadline(seconds=3600),
    )
    return summary


def _size_prompts(fake_llm) -> list[str]:
    return [prompt for prompt in fake_llm.prompts if prompt.startswith('You check the size of companies')]


def test_job_of_a_small_company_is_rejected_and_a_large_company_stays_scored(
    job_store, make_profile, make_fake_llm, monkeypatch
):
    """Checks that the size check rejects with a reason only the job of the small company."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    _add_scored_job(job_store, company='Small', source=models.SourceKind.GREENHOUSE, score=90)
    _add_scored_job(job_store, company='Large', source=models.SourceKind.GREENHOUSE, score=90)
    fake_llm = make_fake_llm([], company_sizes=[_size_answer(Small=20, Large=5000)])

    # when
    summary = _check_company_sizes(job_store=job_store, make_profile=make_profile, fake_llm=fake_llm)

    # then
    assert [job.company for job in job_store.ready_to_prepare(min_score=70)] == ['Large']
    assert summary.rejected_count == 1
    assert summary.rejected_after_scoring == ['Small / Engineer 1: company has about 20 employees']


def test_company_with_a_stored_size_is_not_asked_again(job_store, make_profile, make_fake_llm, monkeypatch):
    """Checks that the size is asked once per company: the fake LLM fails when a size prompt is sent."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    _add_scored_job(job_store, company='Large', source=models.SourceKind.GREENHOUSE, score=90)
    job_store.save_company_size(company='large', size=models.CompanySize(employees=5000, evidence='known'))
    fake_llm = make_fake_llm([])

    # when
    summary = _check_company_sizes(job_store=job_store, make_profile=make_profile, fake_llm=fake_llm)

    # then
    assert _size_prompts(fake_llm) == []
    assert summary.rejected_count == 0


def test_job_of_a_company_the_model_left_out_is_kept_but_not_prepared_or_handed_over(
    job_store, make_profile, make_fake_llm, monkeypatch
):
    """Checks that a company without an answer waits for the next run instead of being rejected or prepared."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    profile = make_profile(min_company_employees=150)
    _add_scored_job(job_store, company='Skipped', source=models.SourceKind.GREENHOUSE, score=90)
    _add_scored_job(job_store, company='Large', source=models.SourceKind.GREENHOUSE, score=90)
    fake_llm = make_fake_llm([], company_sizes=[_size_answer(Large=5000)])

    # when
    summary = _check_company_sizes(job_store=job_store, make_profile=make_profile, fake_llm=fake_llm)
    form_jobs = run_command.ready_form_jobs(job_store=job_store, summary=summary, profile=profile)

    # then
    assert summary.rejected_count == 0
    assert sorted(job.company for job in job_store.ready_to_prepare(min_score=70)) == ['Large', 'Skipped']
    assert [job.company for job in form_jobs] == ['Large']


def test_without_a_minimum_no_size_is_asked_and_nothing_is_rejected(
    job_store, make_profile, make_fake_llm, monkeypatch
):
    """Checks that a profile without a minimum skips the size check."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    _add_scored_job(job_store, company='Small', source=models.SourceKind.GREENHOUSE, score=90)
    fake_llm = make_fake_llm([])

    # when
    summary = _check_company_sizes(
        job_store=job_store, make_profile=make_profile, fake_llm=fake_llm, min_employees=None
    )

    # then
    assert _size_prompts(fake_llm) == []
    assert summary.rejected_count == 0
    assert [job.company for job in job_store.ready_to_prepare(min_score=70)] == ['Small']


def test_llm_error_stops_the_size_check_and_rejects_nothing(job_store, make_profile, make_fake_llm, monkeypatch):
    """Checks that after an LLM error no more batches are asked and the unanswered companies stay scored."""
    # given
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    company_count = company_size.BATCH_SIZE + 1
    for number in range(company_count):
        _add_scored_job(job_store, company=f'Company {number}', source=models.SourceKind.GREENHOUSE, score=90)
    fake_llm = make_fake_llm([], company_sizes=[llm.LlmError('usage limit reached')])

    # when
    summary = _check_company_sizes(job_store=job_store, make_profile=make_profile, fake_llm=fake_llm)

    # then
    assert len(_size_prompts(fake_llm)) == 1
    assert summary.llm_limit_reached is True
    assert summary.rejected_count == 0
    assert len(job_store.ready_to_prepare(min_score=70)) == company_count


def test_manual_job_of_a_small_company_is_rejected(job_store, make_profile, make_fake_llm):
    """Checks that the size check also covers the jobs that already wait for the person."""
    # given
    job = _add_scored_job(job_store, company='Small', source=models.SourceKind.GREENHOUSE, score=90)
    job_store.mark_manual(job=job, reason='apply on the site')
    fake_llm = make_fake_llm([], company_sizes=[_size_answer(Small=20)])

    # when
    summary = _check_company_sizes(job_store=job_store, make_profile=make_profile, fake_llm=fake_llm)

    # then
    assert job_store.with_status(statuses=[models.JobStatus.MANUAL]) == []
    assert summary.rejected_count == 1


def test_filled_job_of_a_small_company_is_rejected_before_it_is_sent(job_store, make_profile, make_fake_llm):
    """Checks that a form filled in an earlier run is not sent to a company that turned out to be small."""
    # given
    job = _add_scored_job(job_store, company='Small', source=models.SourceKind.GREENHOUSE, score=90)
    job_store.mark_filled(job=job)
    fake_llm = make_fake_llm([], company_sizes=[_size_answer(Small=20)])

    # when
    summary = _check_company_sizes(job_store=job_store, make_profile=make_profile, fake_llm=fake_llm)

    # then
    assert job_store.with_status(statuses=[models.JobStatus.FILLED]) == []
    assert summary.rejected_count == 1


def _add_pending_jobs(job_store, *companies: str) -> list[models.Job]:
    jobs = [_job(company=company, external_id=str(number)) for number, company in enumerate(companies)]
    job_store.add(jobs=jobs)
    return jobs


def _keep_jobs_of_big_companies(jobs, job_store, make_profile, fake_llm) -> tuple[list[models.Job], run_command.RunSummary]:
    summary = run_command.RunSummary()
    kept_jobs = run_command.keep_jobs_of_big_companies(
        jobs=jobs,
        profile=make_profile(min_company_employees=200),
        job_store=job_store,
        llm_client=fake_llm,
        summary=summary,
        deadline=run_deadline.RunDeadline(seconds=3600),
    )
    return kept_jobs, summary


def test_every_waiting_job_of_a_small_company_is_rejected_before_scoring(job_store, make_profile, make_fake_llm):
    """Checks that a small company costs one size answer and no score, even when it has many jobs."""
    # given
    jobs = _add_pending_jobs(job_store, 'Agency', 'Large', 'Agency', 'Agency')
    fake_llm = make_fake_llm([], company_sizes=[_size_answer(Agency=30, Large=5000)])

    # when
    kept_jobs, summary = _keep_jobs_of_big_companies(jobs, job_store, make_profile, fake_llm)

    # then
    assert [job.company for job in kept_jobs] == ['Large']
    assert summary.rejected_count == 3
    assert job_store.job_state(job_key=jobs[0].key) == (models.JobStatus.REJECTED, 'company has about 30 employees')
    assert len(_size_prompts(fake_llm)) == 1


def test_company_without_a_size_answer_is_not_scored_and_waits(job_store, make_profile, make_fake_llm):
    """Checks that a company the model left out is neither scored nor rejected, so the next run asks again."""
    # given
    jobs = _add_pending_jobs(job_store, 'Skipped', 'Large')
    fake_llm = make_fake_llm([], company_sizes=[_size_answer(Large=5000)])

    # when
    kept_jobs, summary = _keep_jobs_of_big_companies(jobs, job_store, make_profile, fake_llm)

    # then
    assert [job.company for job in kept_jobs] == ['Large']
    assert summary.rejected_count == 0
    assert [job.company for job in job_store.pending()] == ['Skipped', 'Large']


def test_size_questions_before_scoring_stop_at_the_per_run_cap(job_store, make_profile, make_fake_llm, monkeypatch):
    """Checks that a long queue of new companies costs a few calls a night; the rest waits for the next run."""
    # given
    monkeypatch.setattr(run_command, 'MAX_COMPANIES_ASKED_BEFORE_SCORING', 2)
    jobs = _add_pending_jobs(job_store, 'First', 'Second', 'Third')
    fake_llm = make_fake_llm([], company_sizes=[_size_answer(First=5000, Second=5000)])

    # when
    kept_jobs, _ = _keep_jobs_of_big_companies(jobs, job_store, make_profile, fake_llm)

    # then
    [size_prompt] = _size_prompts(fake_llm)
    assert 'Third' not in size_prompt
    assert [job.company for job in kept_jobs] == ['First', 'Second']


def test_company_with_a_stored_size_is_kept_without_a_question(job_store, make_profile, make_fake_llm):
    """Checks that the size is asked once per company, also before scoring."""
    # given
    jobs = _add_pending_jobs(job_store, 'Large')
    job_store.save_company_size(company='large', size=models.CompanySize(employees=5000, evidence='known'))
    fake_llm = make_fake_llm([])

    # when
    kept_jobs, _ = _keep_jobs_of_big_companies(jobs, job_store, make_profile, fake_llm)

    # then
    assert _size_prompts(fake_llm) == []
    assert [job.company for job in kept_jobs] == ['Large']


def test_without_a_minimum_every_job_goes_to_scoring_without_size_questions(job_store, make_profile, make_fake_llm):
    """Checks that a profile without a minimum skips the size check before scoring."""
    # given
    jobs = _add_pending_jobs(job_store, 'Small')
    fake_llm = make_fake_llm([])

    # when
    kept_jobs = run_command.keep_jobs_of_big_companies(
        jobs=jobs,
        profile=make_profile(min_company_employees=None),
        job_store=job_store,
        llm_client=fake_llm,
        summary=run_command.RunSummary(),
        deadline=run_deadline.RunDeadline(seconds=3600),
    )

    # then
    assert _size_prompts(fake_llm) == []
    assert kept_jobs == jobs


def test_llm_limit_cuts_the_hand_overs_and_not_the_jobs_the_server_sends(run, make_fake_llm, phone_flow, monkeypatch):
    """Checks that the one tailoring left before the LLM limit goes to a form the server sends, not to a captcha job."""
    # given
    monkeypatch.setattr(settings, 'SUBMIT_MODE', models.SubmitMode.DRY_RUN)
    monkeypatch.setattr(settings, 'SCORE_THRESHOLD', 70)
    monkeypatch.setattr(settings, 'AUTO_SUBMIT_SOURCES', ['greenhouse'])
    # The test is about preparing, so no form is opened
    monkeypatch.setattr(settings, 'MAX_SUBMITS_PER_RUN', 0)
    fake_llm = make_fake_llm(
        [_answer(score=90)] * 3,
        tailoring=[_tailoring(), *[llm.LlmError('limit')] * 3],
        claims=[NO_UNSUPPORTED_CLAIMS],
    )

    # when
    summary = run(fake_llm)

    # then
    assert [item.company for item in summary.prepared] == ['Acme']
    assert summary.hand_overs == []
