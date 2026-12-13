import hashlib
import io
import pathlib
import re
import zipfile

from . import applications, run_command

NOT_ALPHANUMERIC = re.compile(r'[^a-z0-9]+')
SHORT_ID_LENGTH = 8
# Telegram accepts a file of 50 MB; the rest is a margin
MAX_ZIP_BYTES = 45 * 1024 * 1024
SCREENSHOT_SUFFIX = '.png'
# Only what the person needs to check or reuse; the form plan stays out
ALLOWED_NAMES = (
    applications.CV_PDF_NAME,
    'cv.md',
    applications.COVER_LETTER_NAME,
    applications.COVER_LETTER_PDF_NAME,
    applications.FORM_ANSWERS_NAME,
)


def _jobs_of_run(summary: run_command.RunSummary) -> dict[str, str]:
    """Return the company of each job of the run that the person may want to look at, by job key."""
    jobs = {
        application.job_key: application.company
        for application in summary.applications
        if application.status in run_command.APPLIED_STATUSES
    }
    for item in [*summary.hand_overs, *summary.manual]:
        if item.job_key is not None:
            jobs.setdefault(item.job_key, item.company)
    return jobs


def folder_name(company: str, job_key: str) -> str:
    """Return a folder name with safe characters only: the company and a short id of the job."""
    short_id = hashlib.sha1(job_key.encode('utf-8')).hexdigest()[:SHORT_ID_LENGTH]
    return f"{NOT_ALPHANUMERIC.sub('-', company.lower()).strip('-') or 'job'}-{short_id}"


def _files_to_pack(files_dir: pathlib.Path, with_screenshots: bool) -> list[pathlib.Path]:
    return sorted(
        path
        for path in files_dir.iterdir()
        if path.is_file() and (path.name in ALLOWED_NAMES or (with_screenshots and path.suffix == SCREENSHOT_SUFFIX))
    )


def _zip(jobs: dict[str, str], with_screenshots: bool) -> bytes | None:
    buffer = io.BytesIO()
    file_count = 0
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for job_key, company in jobs.items():
            files_dir = applications.files_dir(job_key=job_key)
            if not files_dir.is_dir():
                continue
            for path in _files_to_pack(files_dir=files_dir, with_screenshots=with_screenshots):
                archive.write(path, arcname=f'{folder_name(company=company, job_key=job_key)}/{applications.upload_name(file_name=path.name)}')
                file_count += 1
    return buffer.getvalue() if file_count else None


def build_zip(summary: run_command.RunSummary) -> bytes | None:
    """Pack the files of the run's jobs in memory; None when there are none. Screenshots go first if it is too big."""
    jobs = _jobs_of_run(summary=summary)
    archive = _zip(jobs=jobs, with_screenshots=True)
    if archive is not None and len(archive) > MAX_ZIP_BYTES:
        return _zip(jobs=jobs, with_screenshots=False)
    return archive
