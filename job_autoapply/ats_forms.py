import urllib.parse

from . import boards, models

FORM_SOURCES = (
    models.SourceKind.GREENHOUSE,
    models.SourceKind.ASHBY,
    models.SourceKind.LEVER,
    models.SourceKind.WORKABLE,
    models.SourceKind.TEAMTAILOR,
    models.SourceKind.FACTORIAL,
    models.SourceKind.MANATAL,
    models.SourceKind.PINPOINT,
    models.SourceKind.BREEZY,
)

# Sources whose forms show a captcha; the autofill extension runs on their form pages
CAPTCHA_SOURCES = (
    models.SourceKind.ASHBY,
    models.SourceKind.LEVER,
    models.SourceKind.WORKABLE,
)

LEVER_HOST_SUFFIX = 'lever.co'
TEAMTAILOR_JOBS_SEGMENT = 'jobs'
TEAMTAILOR_FORM_SEGMENTS = ['applications', 'new']
FACTORIAL_APPLY_SEGMENT = 'apply'
MANATAL_FORM_HOST = 'www.careers-page.com'
MANATAL_APPLY_SEGMENT = 'apply'
PINPOINT_FORM_SEGMENTS = ['applications', 'new']
BREEZY_APPLY_SEGMENT = 'apply'


def _path_parts(parsed: urllib.parse.SplitResult) -> list[str]:
    return [part for part in parsed.path.split('/') if part]


def _greenhouse_embed_url(job: models.Job) -> str | None:
    """A job whose apply link is on the company site has its form on the board of the ATS."""
    if job.ats_board_slug is None:
        return None
    host = 'job-boards.eu.greenhouse.io' if job.ats_board_region == boards.REGION_EU else 'job-boards.greenhouse.io'
    query = urllib.parse.urlencode({'for': job.ats_board_slug, 'token': job.external_id})
    return f'https://{host}/embed/job_app?{query}'


def _greenhouse_url(job: models.Job, parsed: urllib.parse.SplitResult) -> str | None:
    """The form is on the job page; the embedded form needs its `for` and `token` parameters."""
    if parsed.hostname not in boards.GREENHOUSE_HOSTS:
        return _greenhouse_embed_url(job=job)
    query = urllib.parse.parse_qs(parsed.query)
    if _path_parts(parsed)[:2] == ['embed', 'job_app']:
        return parsed.geturl() if 'for' in query and 'token' in query else None
    return parsed._replace(fragment='').geturl()


def _ashby_url(job: models.Job, parsed: urllib.parse.SplitResult) -> str | None:
    parts = _path_parts(parsed)
    if parsed.hostname != boards.ASHBY_HOST or len(parts) < 2:
        return None
    return f'https://{boards.ASHBY_HOST}/{parts[0]}/{parts[1]}/application'


def _lever_url(job: models.Job, parsed: urllib.parse.SplitResult) -> str | None:
    parts = _path_parts(parsed)
    if parsed.hostname is None or not parsed.hostname.endswith(LEVER_HOST_SUFFIX) or len(parts) < 2:
        return None
    return f'https://{parsed.hostname}/{parts[0]}/{parts[1]}/apply'


def _workable_url(job: models.Job, parsed: urllib.parse.SplitResult) -> str | None:
    """Only a link of the application host is a form; the job-board page of a search result is not."""
    parts = _path_parts(parsed)
    if parsed.hostname != boards.WORKABLE_FORM_HOST or len(parts) < 3 or parts[1] != 'j':
        return None
    return f'https://{boards.WORKABLE_FORM_HOST}/{parts[0]}/j/{parts[2]}/apply/'


def _teamtailor_job_part(parts: list[str]) -> str | None:
    """Return the `<id>-<slug>` part of a `/jobs/<id>-<slug>` path."""
    if len(parts) < 2 or parts[0] != TEAMTAILOR_JOBS_SEGMENT or not parts[1][:1].isdigit():
        return None
    return parts[1]


def _teamtailor_url(job: models.Job, parsed: urllib.parse.SplitResult) -> str | None:
    """The career site has its own domain, so the form stays on the host of the job link."""
    job_part = _teamtailor_job_part(parts=_path_parts(parsed))
    if parsed.hostname is None or job_part is None:
        return None
    return f'https://{parsed.hostname}/{TEAMTAILOR_JOBS_SEGMENT}/{job_part}/{"/".join(TEAMTAILOR_FORM_SEGMENTS)}'


def _factorial_url(job: models.Job, parsed: urllib.parse.SplitResult) -> str | None:
    """The form is `/apply/<job>` on the career site host; the job page and the form link both give it."""
    parts = _path_parts(parsed)
    is_job_path = len(parts) == 2 and parts[0] in (boards.FACTORIAL_JOB_SEGMENT, FACTORIAL_APPLY_SEGMENT)
    if parsed.hostname is None or not is_job_path:
        return None
    return f'https://{boards.factorial_host(host=parsed.hostname)}/{FACTORIAL_APPLY_SEGMENT}/{parts[1]}'


def _manatal_url(job: models.Job, parsed: urllib.parse.SplitResult) -> str | None:
    """The form is `/<career page>/job/<hash>/apply`; only a link of the career page host is a form."""
    parts = _path_parts(parsed)
    if parsed.hostname not in boards.MANATAL_HOSTS or len(parts) < 3 or parts[1] != boards.MANATAL_JOB_SEGMENT:
        return None
    return f'https://{MANATAL_FORM_HOST}/{parts[0]}/{boards.MANATAL_JOB_SEGMENT}/{parts[2]}/{MANATAL_APPLY_SEGMENT}'


def _pinpoint_url(job: models.Job, parsed: urllib.parse.SplitResult) -> str | None:
    """The form is the postings link plus `/applications/new`; the postings link may start with a locale."""
    parts = _path_parts(parsed)
    if not is_pinpoint_host(hostname=parsed.hostname) or boards.PINPOINT_POSTINGS_SEGMENT not in parts[:2]:
        return None
    postings_index = parts.index(boards.PINPOINT_POSTINGS_SEGMENT)
    if len(parts) <= postings_index + 1:
        return None
    posting_path = '/'.join(parts[: postings_index + 2])
    return f'https://{parsed.hostname}/{posting_path}/{"/".join(PINPOINT_FORM_SEGMENTS)}'


def _breezy_url(job: models.Job, parsed: urllib.parse.SplitResult) -> str | None:
    """The form is the job link plus `/apply` on the account host."""
    parts = _path_parts(parsed)
    if not is_breezy_host(hostname=parsed.hostname) or len(parts) < 2 or parts[0] != boards.BREEZY_JOB_SEGMENT:
        return None
    return f'https://{parsed.hostname}/{boards.BREEZY_JOB_SEGMENT}/{parts[1]}/{BREEZY_APPLY_SEGMENT}'


def is_breezy_host(hostname: str | None) -> bool:
    """Check for an account host such as `acme.breezy.hr`; the bare domain is not an account."""
    return hostname is not None and hostname.endswith(boards.BREEZY_HOST_SUFFIX)


def is_pinpoint_host(hostname: str | None) -> bool:
    """Check for an account host such as `acme.pinpointhq.com`; the bare domain is not an account."""
    return hostname is not None and hostname.endswith(boards.PINPOINT_HOST_SUFFIX)


def is_own_factorial_form(requested_url: str, page_hostname: str | None) -> bool:
    """Check that the page is on the current career site host of the requested Factorial form link.

    The old `factorialhr.com` address redirects to `factorial.com`; the host list cannot hold the career sites.
    """
    requested = urllib.parse.urlsplit(requested_url)
    parts = _path_parts(requested)
    is_form_path = len(parts) == 2 and parts[0] == FACTORIAL_APPLY_SEGMENT
    if requested.hostname is None or page_hostname is None or not is_form_path:
        return False
    return page_hostname == boards.factorial_host(host=requested.hostname)


def is_own_teamtailor_form(requested_url: str, page_hostname: str | None) -> bool:
    """Check that the page is still on the host of the requested Teamtailor form link.

    The host list cannot hold the custom domains of the career sites.
    """
    requested = urllib.parse.urlsplit(requested_url)
    parts = _path_parts(requested)
    is_form_path = _teamtailor_job_part(parts=parts) is not None and parts[2:] == TEAMTAILOR_FORM_SEGMENTS
    return is_form_path and page_hostname is not None and page_hostname == requested.hostname


def is_own_site_form(requested_url: str, page_hostname: str | None) -> bool:
    """Check a form on a career site with its own domain: the page must stay on the host of the requested link."""
    return is_own_teamtailor_form(requested_url=requested_url, page_hostname=page_hostname) or is_own_factorial_form(
        requested_url=requested_url, page_hostname=page_hostname
    )


def is_job_not_found_page(page_url: str) -> bool:
    """Check for the page a Greenhouse board shows in place of a closed job."""
    parsed = urllib.parse.urlsplit(page_url)
    query = urllib.parse.parse_qs(parsed.query)
    return parsed.hostname in boards.GREENHOUSE_HOSTS and 'true' in query.get('error', [])


def is_form_host(hostname: str | None) -> bool:
    """Check that a page host belongs to one of the supported ATS platforms."""
    if hostname is None:
        return False
    return (
        hostname in boards.GREENHOUSE_HOSTS
        or hostname == boards.ASHBY_HOST
        or hostname == boards.WORKABLE_FORM_HOST
        or hostname in boards.MANATAL_HOSTS
        or is_pinpoint_host(hostname=hostname)
        or is_breezy_host(hostname=hostname)
        or hostname == LEVER_HOST_SUFFIX
        or hostname.endswith(f'.{LEVER_HOST_SUFFIX}')
    )


def form_url(job: models.Job) -> str | None:
    """Build the link of the application form from the apply link; None if the link has no known shape."""
    parsed = urllib.parse.urlsplit(job.apply_url)
    builders = {
        models.SourceKind.GREENHOUSE: _greenhouse_url,
        models.SourceKind.ASHBY: _ashby_url,
        models.SourceKind.LEVER: _lever_url,
        models.SourceKind.WORKABLE: _workable_url,
        models.SourceKind.TEAMTAILOR: _teamtailor_url,
        models.SourceKind.FACTORIAL: _factorial_url,
        models.SourceKind.MANATAL: _manatal_url,
        models.SourceKind.PINPOINT: _pinpoint_url,
        models.SourceKind.BREEZY: _breezy_url,
    }
    builder = builders.get(job.source)
    return builder(job, parsed) if builder is not None else None
