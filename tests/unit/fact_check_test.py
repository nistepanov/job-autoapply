import pytest

from job_autoapply import fact_check, models, tailor

SOURCE_CV = """\
# Jane Doe
jane@example.com | https://github.com/jane

## Work experience
### Acme — Backend Engineer
- Served 5M+ users, cut costs by 30%
- Worked there 09/2022 - 2024
"""


def _job(company: str = 'Acme', title: str = 'Backend Engineer', location: str = 'Berlin') -> models.Job:
    return models.Job(
        source=models.SourceKind.GREENHOUSE,
        company=company,
        external_id='1',
        title=title,
        location=location,
        description='text',
        apply_url='https://example.com/1',
    )


def _tailored(cv_markdown: str = SOURCE_CV, cover_letter: str = 'Hello team.') -> tailor.Tailored:
    return tailor.Tailored(cv_markdown=cv_markdown, cover_letter=cover_letter)


@pytest.mark.parametrize('generated', ['Served 5M+ users', 'Cut costs by 30%.', 'From 09/2022 to 2024.'])
def test_numbers_from_the_source_are_not_new(generated):
    """Checks that numbers kept from the CV pass, including suffixes, percents, dates and a trailing dot."""
    # when
    new_tokens = fact_check.find_new_tokens(source=SOURCE_CV, generated=generated)

    # then
    assert new_tokens == []


@pytest.mark.parametrize(
    ('generated', 'expected'),
    [
        ('Served 50M+ users', ['50M+']),
        ('Cut costs by 35%.', ['35%']),
        ('Led 20+ engineers and 8 teams', ['20+', '8']),
    ],
)
def test_number_missing_from_the_source_is_reported(generated, expected):
    """Checks that an invented number is found, because employers see it as a fact."""
    # when
    new_tokens = fact_check.find_new_tokens(source=SOURCE_CV, generated=generated)

    # then
    assert new_tokens == expected


def test_unknown_heading_is_reported():
    """Checks that an invented company or role section is found."""
    # given
    generated = SOURCE_CV + '\n### Globex — CTO\n'

    # when
    new_tokens = fact_check.find_new_tokens(source=SOURCE_CV, generated=generated)

    # then
    assert new_tokens == ['### Globex — CTO']


def test_unknown_email_and_url_are_reported():
    """Checks that contact details that are not in the source are found."""
    # given
    generated = 'Mail me: other@example.com or see https://example.org/jane.'

    # when
    new_tokens = fact_check.find_new_tokens(source=SOURCE_CV, generated=generated)

    # then
    assert new_tokens == ['other@example.com', 'https://example.org/jane']


def test_known_email_and_url_pass():
    """Checks that contact lines copied from the source are not reported."""
    # when
    new_tokens = fact_check.find_new_tokens(source=SOURCE_CV, generated='jane@example.com, (https://github.com/jane)')

    # then
    assert new_tokens == []


def test_repeated_new_token_is_reported_once():
    """Checks that the same invented number is listed one time."""
    # when
    new_tokens = fact_check.find_new_tokens(source=SOURCE_CV, generated='99 and 99')

    # then
    assert new_tokens == ['99']


def test_unsupported_claims_come_from_the_llm_answer(make_fake_llm):
    """Checks that the claims listed by the LLM are returned as they are."""
    # given
    fake_llm = make_fake_llm([], claims=[{'unsupported_claims': ['knows Rust']}])

    # when
    claims = fact_check.find_unsupported_claims(
        source_cv=SOURCE_CV, answers_text='', tailored=_tailored(), llm=fake_llm
    )

    # then
    assert claims == ['knows Rust']
    assert 'Hello team.' in fake_llm.prompts[0]


def test_llm_check_is_skipped_when_the_cheap_check_already_failed(make_fake_llm):
    """Checks that no LLM call is spent on a text that already failed."""
    # given
    fake_llm = make_fake_llm([])

    # when
    problems = fact_check.find_problems(
        source_cv=SOURCE_CV, answers_text='', tailored=_tailored(cover_letter='I have 12 years.'), job=_job(), llm=fake_llm
    )

    # then
    assert problems == ['12']
    assert fake_llm.prompts == []


def test_cover_letter_may_use_numbers_from_the_saved_answers(make_fake_llm):
    """Checks that the cover letter is checked against the CV and the answers together."""
    # given
    fake_llm = make_fake_llm([], claims=[{'unsupported_claims': []}])

    # when
    problems = fact_check.find_problems(
        source_cv=SOURCE_CV,
        answers_text='Notice period: 3 months',
        tailored=_tailored(cover_letter='I can start in 3 months.'),
        job=_job(),
        llm=fake_llm,
    )

    # then
    assert problems == []


def test_tailored_cv_may_use_numbers_from_the_project_details_in_the_saved_answers(make_fake_llm):
    """Checks that a CV bullet can take a number from the project details, which the owner wrote and trusts."""
    # given
    fake_llm = make_fake_llm([], claims=[{'unsupported_claims': []}])

    # when
    problems = fact_check.find_problems(
        source_cv=SOURCE_CV,
        answers_text='## Project details\n- AI code review in CI: 1,400+ merge requests in 79 projects.',
        tailored=_tailored(cv_markdown='- Built AI code review in CI: 1,400+ merge requests in 79 projects.'),
        job=_job(),
        llm=fake_llm,
    )

    # then
    assert problems == []


def test_tailored_cv_number_found_in_no_source_is_still_reported(make_fake_llm):
    """Checks that the wider source does not let an invented CV number pass."""
    # given
    fake_llm = make_fake_llm([], claims=[{'unsupported_claims': []}])

    # when
    problems = fact_check.find_problems(
        source_cv=SOURCE_CV,
        answers_text='## Project details\n- AI code review in CI: 1,400+ merge requests.',
        tailored=_tailored(cv_markdown='- Built AI code review in CI: 2,000+ merge requests.'),
        job=_job(),
        llm=fake_llm,
    )

    # then
    assert problems == ['2,000+']


def test_number_without_its_plus_sign_is_not_a_new_fact():
    """Checks that writing 150k for 150k+ passes, because it only drops the plus."""
    # when
    new_tokens = fact_check.find_new_tokens(source='Handled 150k+ RPS on 20+ services.', generated='Handled 150k RPS on 20 services.')

    # then
    assert new_tokens == []


def test_bigger_number_is_still_a_new_fact():
    """Checks that the plus rule does not let a changed number pass."""
    # when
    new_tokens = fact_check.find_new_tokens(source='Handled 150k+ RPS.', generated='Handled 200k RPS.')

    # then
    assert new_tokens == ['200k']


@pytest.mark.parametrize('generated', ['150,000 RPS', '150K RPS', '150k+ RPS', '0.15m RPS'])
def test_same_number_written_another_way_is_not_a_new_fact(generated):
    """Checks that 150k+ in the CV may appear as 150,000 or 150K in the letter."""
    # when
    new_tokens = fact_check.find_new_tokens(source='Handled 150k+ RPS.', generated=generated)

    # then
    assert new_tokens == []


def test_failure_reason_lists_only_the_first_problems():
    """Checks that a long list of problems does not make the reason too long."""
    # when
    reason = fact_check.failure_reason(problems=['1', '2', '3', '4'])

    # then
    assert reason == 'fact check failed: 1; 2; 3'


def test_cover_letter_may_name_a_company_title_and_location_that_have_digits(make_fake_llm):
    """Checks that N26, Check24 and L5 in the job data do not fail the check as invented numbers."""
    # given
    fake_llm = make_fake_llm([], claims=[{'unsupported_claims': []}])
    letter = 'Dear N26 Hiring Team, I want to join as Backend Engineer L5 in Berlin 10115.'

    # when
    problems = fact_check.find_problems(
        source_cv=SOURCE_CV,
        answers_text='',
        tailored=_tailored(cover_letter=letter),
        job=_job(company='N26', title='Backend Engineer L5', location='Berlin 10115'),
        llm=fake_llm,
    )

    # then
    assert problems == []


def test_numbers_of_the_job_description_are_still_not_trusted(make_fake_llm):
    """Checks that only company, title and location count as facts, so a number from the ad is not claimed."""
    # given
    job = _job()
    job.description = 'We pay 120k.'

    # when
    problems = fact_check.find_problems(
        source_cv=SOURCE_CV,
        answers_text='',
        tailored=_tailored(cover_letter='I accept 120k.'),
        job=job,
        llm=make_fake_llm([]),
    )

    # then
    assert problems == ['120k']


@pytest.mark.parametrize('generated', ['over 5 million records', 'over 5 Million records'])
def test_number_written_with_a_scale_word_matches_the_short_form(generated):
    """Checks that "5 million" in the letter matches "5M+" in the CV, so it is not a new fact."""
    # when
    new_tokens = fact_check.find_new_tokens(source='Migrated 5M+ records.', generated=generated)

    # then
    assert new_tokens == []


def test_different_number_with_a_scale_word_is_a_new_fact():
    """Checks that "6 million" is still caught when the CV says "5M+"."""
    # when
    new_tokens = fact_check.find_new_tokens(source='Migrated 5M+ records.', generated='over 6 million records')

    # then
    assert new_tokens == ['6m']


def test_number_with_dots_as_thousands_separator_is_not_a_new_fact():
    """Checks that a Spanish or German form may write the salary 80000 as 80.000."""
    # when
    new_tokens = fact_check.find_new_tokens(source='Salary expectation: 80000 EUR', generated='80.000 EUR')

    # then
    assert new_tokens == []


def test_phone_number_without_its_country_code_is_not_a_new_fact():
    """Checks that a phone field with its own country box may take only the national part of the saved number."""
    # when
    new_tokens = fact_check.find_new_tokens(source='phone: "+15550123456"', generated='5550123456')

    # then
    assert new_tokens == []


def test_short_end_of_a_known_number_is_still_a_new_fact():
    """Checks that the phone rule does not let a short number pass only because a long known number ends with it."""
    # when
    new_tokens = fact_check.find_new_tokens(source='phone: "+15550123456"', generated='Cut costs by 3456 EUR.')

    # then
    assert new_tokens == ['3456']
