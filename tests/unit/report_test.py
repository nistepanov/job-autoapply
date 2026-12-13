import datetime

import attr
import pytest

from job_autoapply import models, phone_link, report, run_command, settings, stats

NOW = datetime.datetime(2026, 12, 9, 12, 0, tzinfo=datetime.timezone.utc)
EMPTY_STATS = stats.compute(applications=[], now=NOW)


def _application(
    status: models.ApplicationStatus, title: str = 'Engineer', company: str = 'Acme', url: str = 'https://example.com/jobs/1?a=1&b=2'
) -> models.Application:
    return models.Application(
        job_key=f'greenhouse:{company}:{title}',
        company=company,
        title=title,
        source=models.SourceKind.GREENHOUSE,
        apply_url=url,
        mode=models.ApplicationMode.AUTO,
        status=status,
        attempted_at=NOW,
    )


def _manual(number: int = 1, reason: str = 'captcha') -> run_command.ManualJob:
    return run_command.ManualJob(
        company=f'Manual{number}', title=f'Job {number}', reason=reason, apply_url=f'https://example.com/m{number}'
    )


@pytest.fixture
def auto_mode(monkeypatch):
    monkeypatch.setattr(settings, 'SUBMIT_MODE', models.SubmitMode.AUTO)


@pytest.fixture
def dry_run_mode(monkeypatch):
    monkeypatch.setattr(settings, 'SUBMIT_MODE', models.SubmitMode.DRY_RUN)


def _first_line(summary: run_command.RunSummary, run_stats: stats.Stats = EMPTY_STATS) -> str:
    return report.build_message(summary=summary, run_stats=run_stats).splitlines()[0]


def test_auto_run_headline_has_sent_count_and_manual_count(auto_mode):
    """Checks that the first line, which the chat list shows, carries the whole result."""
    # given
    sent = [_application(status=models.ApplicationStatus.SENT, company=f'Co{number}') for number in range(3)]
    summary = run_command.RunSummary(applications=sent, manual=[_manual(number=1), _manual(number=2)])

    # then
    assert _first_line(summary=summary) == '✅ <b>3 sent</b> · 2 need a look'


def test_auto_run_headline_without_manual_jobs_has_no_manual_part(auto_mode):
    """Checks that an empty part is not shown."""
    # given
    summary = run_command.RunSummary(applications=[_application(status=models.ApplicationStatus.SENT)])

    # then
    assert _first_line(summary=summary) == '✅ <b>1 sent</b>'


def test_dry_run_headline_counts_filled_forms_and_one_manual_job(dry_run_mode):
    """Checks the dry run headline, with the singular form for one job."""
    # given
    summary = run_command.RunSummary(
        applications=[_application(status=models.ApplicationStatus.FILLED, title=f'T{number}') for number in range(3)],
        manual=[_manual(number=1)],
    )

    # then
    assert _first_line(summary=summary) == '🧪 <b>3 filled</b> · 1 needs a look'


def test_failed_run_headline_shows_the_error_class(auto_mode):
    """Checks that the person sees at once that the run did not finish, and why."""
    # then
    assert _first_line(summary=run_command.RunSummary(failure='TimeoutError')) == '⚠️ <b>Run failed</b> · TimeoutError'


@pytest.mark.parametrize(
    ('summary', 'reason'),
    [
        (run_command.RunSummary(llm_limit_reached=True, llm_stopped=True, daily_cap_reached=True), 'LLM limit reached'),
        (run_command.RunSummary(llm_stopped=True), 'LLM errors'),
        (run_command.RunSummary(daily_cap_reached=True), 'daily cap reached'),
        (
            run_command.RunSummary(scored=[run_command.ScoredJob(score=40, company='Acme', title='Job')]),
            'no jobs above the score threshold',
        ),
        (run_command.RunSummary(), 'no new matches'),
    ],
)
def test_nothing_sent_headline_names_the_reason_of_the_run(auto_mode, summary, reason):
    """Checks that the headline of an empty run says why nothing was sent, in order of importance."""
    # then
    assert _first_line(summary=summary) == f'💤 <b>Nothing sent</b> · {reason}'


def test_sent_jobs_are_bullet_lines_with_the_company_as_link_and_a_cut_title(auto_mode):
    """Checks that each sent job is one escaped line, and a long title is cut to 50 characters."""
    # given
    summary = run_command.RunSummary(
        applications=[_application(status=models.ApplicationStatus.SENT, company='A&B', title='<b>' + 'x' * 80)]
    )

    # when
    lines = report.build_message(summary=summary, run_stats=EMPTY_STATS).splitlines()

    # then
    link = 'https://example.com/jobs/1?a=1&amp;b=2'
    assert lines[lines.index('<b>Sent</b>') + 1] == f'• <a href="{link}">A&amp;B</a> — &lt;b&gt;' + 'x' * 46 + '…'


def test_dry_run_lists_filled_forms_under_their_own_title(dry_run_mode):
    """Checks the section title of a dry run."""
    # given
    summary = run_command.RunSummary(applications=[_application(status=models.ApplicationStatus.FILLED)])

    # then
    assert '<b>Filled</b>' in report.build_message(summary=summary, run_stats=EMPTY_STATS).splitlines()


def test_manual_list_is_capped_at_ten_with_short_reasons_and_a_more_line(auto_mode):
    """Checks that the manual list holds one run of jobs: ten lines, a short reason in italics, then the rest as a count."""
    # given
    summary = run_command.RunSummary(manual=[_manual(number=number, reason='fact check failed: x') for number in range(13)])

    # when
    lines = report.build_message(summary=summary, run_stats=EMPTY_STATS).splitlines()

    # then
    start = lines.index('<b>Needs a look</b>')
    assert lines[start + 1] == '• <a href="https://example.com/m0">Manual0</a> — Job 0 · <i>fact check</i>'
    assert lines[start + 10].startswith('• <a href="https://example.com/m9">')
    assert lines[start + 11] == '+3 more'


@pytest.mark.parametrize(
    'status', [models.ApplicationStatus.FAILED, models.ApplicationStatus.UNCONFIRMED]
)
def test_run_that_tried_forms_and_sent_none_does_not_say_nothing_was_sent(auto_mode, status):
    """Checks that failed forms are told in the headline, not hidden behind "no new matches"."""
    # given
    summary = run_command.RunSummary(applications=[_application(status=status, title=f'Job {number}') for number in range(10)])

    # then
    assert _first_line(summary=summary) == '⚠️ <b>0 sent</b> · 10 forms failed'


@pytest.mark.parametrize(
    ('reason', 'expected'),
    [
        ('captcha', 'captcha'),
        ('no answer for: Why us?', 'unknown question'),
        ('fact check failed: new number', 'fact check'),
        ('apply on the site: the apply link has no known form', 'apply on site'),
        ('no confirmation after submit', 'no confirmation'),
        ('submit started, no result recorded', 'no confirmation'),
        ('e-mail code needed', 'e-mail code'),
        ('failed: e-mail code needed', 'e-mail code'),
        ('failed: timeout', 'form failed'),
        ('failed: cannot fill the form: TimeoutError', 'form failed'),
        ('failed: cannot click submit: TimeoutError', 'submit failed'),
        ('failed: the form needs corrections', 'form incomplete'),
        ('unknown question: Location', 'unknown question'),
        ('some other long reason that goes on and on', 'some other long reason that g…'),
        (None, ''),
    ],
)
def test_long_internal_reasons_become_short_phrases(reason, expected):
    """Checks the mapping of reasons to phrases of at most 30 characters."""
    # then
    assert report.short_reason(reason=reason) == expected


def test_scored_rejected_and_unsupported_jobs_are_never_listed(auto_mode):
    """Checks that the body never lists jobs that need no action, and that the footer shows the new count."""
    # given
    summary = run_command.RunSummary(
        new_count=12,
        new_companies_by_source={'greenhouse': 2, 'ashby': 3},
        rejected_after_scoring=['Hidden rejected: no'],
        scored=[run_command.ScoredJob(score=70, company='Hidden Co', title='Hidden scored')],
        unsupported=[_manual(number=7)],
    )

    # when
    message = report.build_message(summary=summary, run_stats=EMPTY_STATS)

    # then
    assert 'Hidden' not in message
    assert 'Manual7' not in message
    assert message.splitlines()[-1] == '<i>📊 today 0 · week 0 · total 0 · new 12 · companies +5</i>'


def test_sections_are_separated_by_blank_lines_and_empty_ones_are_left_out(auto_mode):
    """Checks the layout of a typical run."""
    # given
    summary = run_command.RunSummary(
        applications=[_application(status=models.ApplicationStatus.SENT, company='Pennylane', title='Engineer')],
        manual=[_manual(number=1, reason='captcha')],
    )

    # when
    sections = report.build_message(summary=summary, run_stats=EMPTY_STATS).split('\n\n')

    # then
    assert [section.splitlines()[0] for section in sections] == [
        '✅ <b>1 sent</b> · 1 needs a look',
        '<b>Sent</b>',
        '<b>Needs a look</b>',
        '<i>📊 today 0 · week 0 · total 0 · new 0 · companies +0</i>',
    ]


def test_text_from_jobs_is_escaped_so_telegram_does_not_read_it_as_markup(auto_mode):
    """Checks that a title with angle brackets cannot break the HTML of the message."""
    # given
    summary = run_command.RunSummary(
        manual=[run_command.ManualJob(company='A&B', title='<b>Boss', reason='x < y', apply_url='https://e.com')]
    )

    # then
    assert '• <a href="https://e.com">A&amp;B</a> — &lt;b&gt;Boss · <i>x &lt; y</i>' in report.build_message(summary=summary, run_stats=EMPTY_STATS)


def test_huge_sent_list_is_cut_to_fit_the_telegram_limit(auto_mode):
    """Checks that the report is always one message: a long sent list is cut and the rest is counted."""
    # given
    applications = [
        _application(status=models.ApplicationStatus.SENT, company=f'Company{number}', title='T' * 200, url='https://e.com/' + 'u' * 400)
        for number in range(100)
    ]
    summary = run_command.RunSummary(applications=applications, manual=[_manual(number=1)])

    # when
    message = report.build_message(summary=summary, run_stats=EMPTY_STATS)

    # then
    assert len(message) <= report.MESSAGE_LIMIT
    assert message.splitlines()[0].startswith('✅ <b>100 sent</b>')
    assert ' more' in message


def _hand_over(number: int = 1, url_length: int = 40) -> run_command.ManualJob:
    return run_command.ManualJob(
        company=f'Hand{number}',
        title=f'Role {number}',
        reason='captcha',
        apply_url='https://example.com/' + 'u' * url_length + str(number),
    )


def test_headline_counts_sent_then_hand_overs_then_the_jobs_that_need_a_look(auto_mode):
    """Checks that the preview line shows hand-overs apart from failures, so a run is not read as "2 sent, 8 failed"."""
    # given
    sent = [_application(status=models.ApplicationStatus.SENT, company=f'Co{number}') for number in range(2)]
    summary = run_command.RunSummary(
        applications=sent, hand_overs=[_hand_over(number=number) for number in range(8)], manual=[_manual()]
    )

    # then
    assert _first_line(summary=summary) == '✅ <b>2 sent</b> · 8 to apply by hand · 1 needs a look'


def test_run_with_only_hand_overs_does_not_say_nothing_was_sent(auto_mode):
    """Checks that a run whose result is jobs for the person has a headline about them."""
    # given
    summary = run_command.RunSummary(hand_overs=[_hand_over()], manual=[_manual(number=1), _manual(number=2)])

    # then
    assert _first_line(summary=summary) == '🖐 <b>1 to apply by hand</b> · 2 need a look'


def test_hand_overs_have_their_own_section_without_reasons_and_apart_from_the_manual_list(auto_mode):
    """Checks that a hand-over line has the company link and the title only, and the manual list keeps its reasons."""
    # given
    summary = run_command.RunSummary(hand_overs=[_hand_over(number=1)], manual=[_manual(number=2, reason='fact check failed: x')])

    # when
    lines = report.build_message(summary=summary, run_stats=EMPTY_STATS).splitlines()

    # then
    hand_start = lines.index('<b>Apply by hand</b>')
    look_start = lines.index('<b>Needs a look</b>')
    assert hand_start < look_start
    assert lines[hand_start + 1] == f'• <a href="https://example.com/{"u" * 40}1">Hand1</a> — Role 1'
    assert lines[look_start + 1].endswith('<i>fact check</i>')
    assert '🖐' not in '\n'.join(lines[1:])


def test_hand_over_line_has_the_autofill_link_only_when_the_job_has_one(auto_mode):
    """Checks that the autofill link follows the form link in the line, and a job without it keeps the plain line."""
    # given
    with_autofill = attr.evolve(_hand_over(number=1), signed_link='https://example.org/apply/abc/def')
    summary = run_command.RunSummary(hand_overs=[with_autofill, _hand_over(number=2)])

    # when
    lines = report.build_message(summary=summary, run_stats=EMPTY_STATS).splitlines()

    # then
    hand_start = lines.index('<b>Apply by hand</b>')
    assert lines[hand_start + 1] == (
        f'• <a href="https://example.com/{"u" * 40}1">Hand1</a> — Role 1'
        f' · <a href="https://example.org/apply/abc/def/go">✍️ autofill</a>'
    )
    assert lines[hand_start + 2] == f'• <a href="https://example.com/{"u" * 40}2">Hand2</a> — Role 2'
    assert '📱' not in ''.join(lines)


def test_autofill_link_replaces_a_fragment_that_the_apply_link_already_has():
    """Checks that the apply link keeps one fragment only, the one that the extension reads."""
    # when
    link = phone_link.autofill_link(
        apply_url='https://jobs.example.com/1#apply', signed_link='https://example.org/apply/abc/def'
    )

    # then
    assert link == 'https://jobs.example.com/1#autoapply=https://example.org/apply/abc/def/fill.json'


def test_a_full_run_of_hand_overs_fits_in_one_message_with_all_lines(auto_mode):
    """Checks that the cap of hand-overs is listed in full, with long links, inside the Telegram limit."""
    # given
    summary = run_command.RunSummary(
        hand_overs=[_hand_over(number=number, url_length=100) for number in range(settings.MAX_HAND_OVERS_PER_RUN)],
        manual=[_manual(number=number) for number in range(3)],
    )

    # when
    message = report.build_message(summary=summary, run_stats=EMPTY_STATS)

    # then
    assert len(message) <= report.MESSAGE_LIMIT
    assert ' more' not in message
    assert message.count('Hand') == settings.MAX_HAND_OVERS_PER_RUN


def test_huge_hand_over_list_is_cut_and_counted_to_fit_the_telegram_limit(auto_mode, monkeypatch):
    """Checks that a raised cap of hand-overs still gives one message: the list is cut and the rest is counted."""
    # given
    monkeypatch.setattr(settings, 'MAX_HAND_OVERS_PER_RUN', 100)
    summary = run_command.RunSummary(hand_overs=[_hand_over(number=number, url_length=290) for number in range(100)])

    # when
    message = report.build_message(summary=summary, run_stats=EMPTY_STATS)

    # then
    assert len(message) <= report.MESSAGE_LIMIT
    assert ' more' in message


def test_hand_over_title_has_the_open_all_link_when_a_hand_over_has_an_autofill_link(auto_mode, monkeypatch):
    """Checks that one tap in the report opens every waiting form, when the extension can serve them."""
    # given
    monkeypatch.setattr(settings, 'PHONE_ASSIST_BASE_URL', 'https://example.org/apply')
    monkeypatch.setattr(settings, 'PHONE_ASSIST_SECRET', 'top-secret')
    with_autofill = attr.evolve(_hand_over(number=1), signed_link='https://example.org/apply/abc/def')
    summary = run_command.RunSummary(hand_overs=[with_autofill, _hand_over(number=2)])

    # when
    lines = report.build_message(summary=summary, run_stats=EMPTY_STATS).splitlines()

    # then
    assert f'<b>Apply by hand · <a href="{phone_link.open_all_link()}">📋 review and open</a></b>' in lines


def test_hand_over_title_has_no_open_all_link_when_no_hand_over_has_an_autofill_link(auto_mode, monkeypatch):
    """Checks that the link is not shown when there is nothing for the extension to open."""
    # given
    monkeypatch.setattr(settings, 'PHONE_ASSIST_BASE_URL', 'https://example.org/apply')
    monkeypatch.setattr(settings, 'PHONE_ASSIST_SECRET', 'top-secret')
    summary = run_command.RunSummary(hand_overs=[_hand_over(number=1)])

    # when
    lines = report.build_message(summary=summary, run_stats=EMPTY_STATS).splitlines()

    # then
    assert '<b>Apply by hand</b>' in lines
    assert 'open all' not in ''.join(lines)
