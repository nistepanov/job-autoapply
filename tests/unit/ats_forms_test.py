import pytest

from job_autoapply import ats_forms, models


def _job(source: models.SourceKind, apply_url: str) -> models.Job:
    return models.Job(
        source=source,
        company='Acme',
        external_id='1',
        title='Engineer',
        location='Berlin',
        description='text',
        apply_url=apply_url,
    )


@pytest.mark.parametrize(
    ('source', 'apply_url', 'expected'),
    [
        (
            models.SourceKind.GREENHOUSE,
            'https://boards.greenhouse.io/acme/jobs/4001',
            'https://boards.greenhouse.io/acme/jobs/4001',
        ),
        (
            models.SourceKind.GREENHOUSE,
            'https://job-boards.greenhouse.io/acme/jobs/4001#app',
            'https://job-boards.greenhouse.io/acme/jobs/4001',
        ),
        (
            models.SourceKind.GREENHOUSE,
            'https://boards.greenhouse.io/embed/job_app?for=acme&token=4001',
            'https://boards.greenhouse.io/embed/job_app?for=acme&token=4001',
        ),
        (
            models.SourceKind.ASHBY,
            'https://jobs.ashbyhq.com/acme/abc-123',
            'https://jobs.ashbyhq.com/acme/abc-123/application',
        ),
        (
            models.SourceKind.ASHBY,
            'https://jobs.ashbyhq.com/acme/abc-123/application',
            'https://jobs.ashbyhq.com/acme/abc-123/application',
        ),
        (
            models.SourceKind.LEVER,
            'https://jobs.lever.co/acme/abc-123',
            'https://jobs.lever.co/acme/abc-123/apply',
        ),
        (
            models.SourceKind.LEVER,
            'https://jobs.eu.lever.co/acme/abc-123/apply',
            'https://jobs.eu.lever.co/acme/abc-123/apply',
        ),
        (
            models.SourceKind.WORKABLE,
            'https://apply.workable.com/acme/j/ABC123/apply/',
            'https://apply.workable.com/acme/j/ABC123/apply/',
        ),
        (
            models.SourceKind.WORKABLE,
            'https://apply.workable.com/acme/j/ABC123/?utm_source=x',
            'https://apply.workable.com/acme/j/ABC123/apply/',
        ),
        (
            models.SourceKind.TEAMTAILOR,
            'https://jobs.acme.example/jobs/8845245-senior-engineer',
            'https://jobs.acme.example/jobs/8845245-senior-engineer/applications/new',
        ),
        (
            models.SourceKind.TEAMTAILOR,
            'https://acme.teamtailor.com/jobs/8845245-senior-engineer/applications/new?utm_source=x',
            'https://acme.teamtailor.com/jobs/8845245-senior-engineer/applications/new',
        ),
        (
            models.SourceKind.FACTORIAL,
            'https://acme.factorial.com/job_posting/ai-engineer-335029',
            'https://acme.factorial.com/apply/ai-engineer-335029',
        ),
        (
            models.SourceKind.FACTORIAL,
            'https://acme.factorialhr.com/job_posting/ai-engineer-335029?utm_source=x',
            'https://acme.factorial.com/apply/ai-engineer-335029',
        ),
        (
            models.SourceKind.FACTORIAL,
            'https://jobs.acme.example/apply/ai-engineer-335029',
            'https://jobs.acme.example/apply/ai-engineer-335029',
        ),
        (
            models.SourceKind.MANATAL,
            'https://www.careers-page.com/acme/job/AB12CD34',
            'https://www.careers-page.com/acme/job/AB12CD34/apply',
        ),
        (
            models.SourceKind.MANATAL,
            'https://careers-page.com/acme/job/AB12CD34/apply?utm_source=x',
            'https://www.careers-page.com/acme/job/AB12CD34/apply',
        ),
        (
            models.SourceKind.PINPOINT,
            'https://acme.pinpointhq.com/en/postings/6fc547ee-1',
            'https://acme.pinpointhq.com/en/postings/6fc547ee-1/applications/new',
        ),
        (
            models.SourceKind.PINPOINT,
            'https://acme.pinpointhq.com/en/postings/6fc547ee-1/applications/new?x=1',
            'https://acme.pinpointhq.com/en/postings/6fc547ee-1/applications/new',
        ),
        (
            models.SourceKind.PINPOINT,
            'https://acme.pinpointhq.com/postings/6fc547ee-1',
            'https://acme.pinpointhq.com/postings/6fc547ee-1/applications/new',
        ),
        (
            models.SourceKind.BREEZY,
            'https://acme.breezy.hr/p/1df4-automation-tester',
            'https://acme.breezy.hr/p/1df4-automation-tester/apply',
        ),
        (
            models.SourceKind.BREEZY,
            'https://acme.breezy.hr/p/1df4-automation-tester/apply?source=x',
            'https://acme.breezy.hr/p/1df4-automation-tester/apply',
        ),
    ],
)
def test_form_url_is_built_from_the_apply_url(source, apply_url, expected):
    """Checks each supported link shape: the form link of every ATS, with the job on the page or `/apply`."""
    # when
    actual = ats_forms.form_url(job=_job(source=source, apply_url=apply_url))

    # then
    assert actual == expected


@pytest.mark.parametrize(
    ('source', 'apply_url'),
    [
        (models.SourceKind.GREENHOUSE, 'https://careers.acme.com/jobs?gh_jid=4001'),
        (models.SourceKind.GREENHOUSE, 'https://boards.greenhouse.io/embed/job_app?for=acme'),
        (models.SourceKind.ASHBY, 'https://jobs.ashbyhq.com/acme'),
        (models.SourceKind.LEVER, 'https://example.com/acme/abc'),
        (models.SourceKind.ARBEITNOW, 'https://www.arbeitnow.com/jobs/acme-1'),
        (models.SourceKind.WORKABLE, 'https://jobs.workable.com/view/qs9D6LuzTmBNdGP5SLPhUj/engineer-at-acme'),
        (models.SourceKind.WORKABLE, 'https://apply.workable.com/acme/'),
        (models.SourceKind.WORKABLE, 'https://apply.workable.com/j/ABC123/apply'),
        (models.SourceKind.TEAMTAILOR, 'https://jobs.acme.example/jobs'),
        (models.SourceKind.TEAMTAILOR, 'https://jobs.acme.example/about/1-team'),
        (models.SourceKind.FACTORIAL, 'https://acme.factorial.com/'),
        (models.SourceKind.FACTORIAL, 'https://acme.factorial.com/about/ai-engineer-335029'),
        (models.SourceKind.FACTORIAL, 'https://acme.factorial.com/apply/ai-engineer-335029/extra'),
        (models.SourceKind.MANATAL, 'https://www.careers-page.com/acme'),
        (models.SourceKind.MANATAL, 'https://www.careers-page.com/acme/terms-and-conditions'),
        (models.SourceKind.MANATAL, 'https://jobs.acme.example/acme/job/AB12CD34'),
        (models.SourceKind.PINPOINT, 'https://acme.pinpointhq.com/en/postings'),
        (models.SourceKind.PINPOINT, 'https://acme.pinpointhq.com/en/about'),
        (models.SourceKind.PINPOINT, 'https://jobs.acme.example/en/postings/6fc547ee-1'),
        (models.SourceKind.BREEZY, 'https://acme.breezy.hr/'),
        (models.SourceKind.BREEZY, 'https://acme.breezy.hr/json'),
        (models.SourceKind.BREEZY, 'https://jobs.acme.example/p/1df4-automation-tester'),
    ],
)
def test_form_url_is_none_when_the_apply_url_has_no_known_shape(source, apply_url):
    """Checks that a link we cannot turn into a form is reported, so the job goes to the manual queue."""
    # when
    actual = ats_forms.form_url(job=_job(source=source, apply_url=apply_url))

    # then
    assert actual is None


@pytest.mark.parametrize(
    ('hostname', 'expected'),
    [
        ('boards.greenhouse.io', True),
        ('job-boards.eu.greenhouse.io', True),
        ('jobs.ashbyhq.com', True),
        ('jobs.lever.co', True),
        ('jobs.eu.lever.co', True),
        ('apply.workable.com', True),
        ('www.careers-page.com', True),
        ('careers-page.com', True),
        ('evilcareers-page.com', False),
        ('acme.pinpointhq.com', True),
        ('evilpinpointhq.com', False),
        ('acme.breezy.hr', True),
        ('evilbreezy.hr', False),
        ('jobs.workable.com', False),
        ('evilapply.workable.com', False),
        ('evillever.co', False),
        ('example.com', False),
        (None, False),
    ],
)
def test_only_ats_hosts_are_form_hosts(hostname, expected):
    """Checks the host guard that stops a redirect to a foreign site from getting our answers."""
    # then
    assert ats_forms.is_form_host(hostname) == expected


@pytest.mark.parametrize(
    ('region', 'expected'),
    [
        ('us', 'https://job-boards.greenhouse.io/embed/job_app?for=acme&token=1'),
        ('eu', 'https://job-boards.eu.greenhouse.io/embed/job_app?for=acme&token=1'),
    ],
)
def test_greenhouse_job_with_a_company_site_link_gets_the_form_of_its_board(region, expected):
    """Checks that the stored board turns a company-site apply link into the embedded ATS form."""
    # given
    job = _job(source=models.SourceKind.GREENHOUSE, apply_url='https://careers.acme.com/jobs?gh_jid=1')
    job.ats_board_slug = 'acme'
    job.ats_board_region = region

    # when
    actual = ats_forms.form_url(job=job)

    # then
    assert actual == expected


@pytest.mark.parametrize(
    ('requested_url', 'page_hostname', 'expected'),
    [
        ('https://jobs.acme.example/jobs/1-engineer/applications/new', 'jobs.acme.example', True),
        ('https://jobs.acme.example/jobs/1-engineer/applications/new', 'evil.example', False),
        ('https://jobs.acme.example/jobs/1-engineer/applications/new', None, False),
        ('https://jobs.acme.example/jobs/1-engineer', 'jobs.acme.example', False),
        ('https://jobs.acme.example/other/1-engineer/applications/new', 'jobs.acme.example', False),
        ('https://jobs.acme.example/jobs/1-engineer/applications/new/extra', 'jobs.acme.example', False),
    ],
)
def test_teamtailor_form_is_accepted_only_on_the_host_of_its_own_link(requested_url, page_hostname, expected):
    """Checks that a custom career domain passes the host guard, but a redirect to another host does not."""
    # when
    actual = ats_forms.is_own_teamtailor_form(requested_url=requested_url, page_hostname=page_hostname)

    # then
    assert actual == expected


@pytest.mark.parametrize(
    ('requested_url', 'page_hostname', 'expected'),
    [
        ('https://acme.factorial.com/apply/engineer-1', 'acme.factorial.com', True),
        ('https://acme.factorialhr.com/apply/engineer-1', 'acme.factorial.com', True),
        ('https://jobs.acme.example/apply/engineer-1', 'jobs.acme.example', True),
        ('https://acme.factorial.com/apply/engineer-1', 'evil.example', False),
        ('https://acme.factorial.com/apply/engineer-1', None, False),
        ('https://acme.factorial.com/job_posting/engineer-1', 'acme.factorial.com', False),
        ('https://acme.factorial.com/apply/engineer-1/extra', 'acme.factorial.com', False),
    ],
)
def test_factorial_form_is_accepted_only_on_the_current_host_of_its_own_link(requested_url, page_hostname, expected):
    """Checks that the old address and a custom domain pass the host guard, but a redirect to another host does not."""
    # when
    actual = ats_forms.is_own_factorial_form(requested_url=requested_url, page_hostname=page_hostname)

    # then
    assert actual == expected


@pytest.mark.parametrize(
    ('page_url', 'expected'),
    [
        ('https://job-boards.greenhouse.io/telnyx54?error=true', True),
        ('https://job-boards.greenhouse.io/telnyx54/jobs/8231429003', False),
        ('https://jobs.example.com/telnyx54?error=true', False),
    ],
)
def test_job_not_found_page_is_a_greenhouse_page_with_the_error_parameter(page_url, expected):
    """Checks that only a Greenhouse page with `error=true` counts as the page of a closed job."""
    # when
    actual = ats_forms.is_job_not_found_page(page_url=page_url)

    # then
    assert actual == expected
