import base64
import collections.abc
import pathlib
import threading

import attr

from . import applications, ats_forms, form_mapper, models, phone_link, settings, store, submit_command

CV_FILE_KEY = 'cv'
COVER_LETTER_FILE_KEY = 'cover_letter'
SENT_MESSAGE_TEMPLATE = '✅ Sent with autofill: {company} — {title}'


def _file_payload(path: pathlib.Path) -> dict[str, str]:
    return {'name': applications.upload_name(file_name=path.name), 'base64': base64.b64encode(path.read_bytes()).decode('ascii')}


def _action_payload(action: form_mapper.FormAction, label: str) -> dict[str, str]:
    return {'field_id': action.field_id, 'label': label, 'action': str(action.action), 'value': action.value}


def has_autofill_data(job_key: str) -> bool:
    """Tell whether the plan, the fields and the CV of a job are saved."""
    job_dir = applications.files_dir(job_key=job_key)
    autofill_file_names = (applications.FORM_PLAN_NAME, applications.FORM_FIELDS_NAME, applications.CV_PDF_NAME)
    return all((job_dir / name).is_file() for name in autofill_file_names)


def build_payload(job: models.Job) -> dict | None:
    """Give the data for the autofill of a job; None when the saved plan, the saved fields or the CV is missing."""
    job_dir = applications.files_dir(job_key=job.key)
    plan = applications.load_form_plan(job_dir=job_dir)
    fields = applications.load_form_fields(job_dir=job_dir)
    cv_path = job_dir / applications.CV_PDF_NAME
    if plan is None or fields is None or not cv_path.is_file():
        return None
    actions = [
        _action_payload(action=action, label=fields[action.field_id].label)
        for action in plan.actions
        if action.field_id in fields and action.action != form_mapper.FieldAction.SKIP
    ]
    files = {CV_FILE_KEY: _file_payload(path=cv_path)}
    letter_path = job_dir / applications.COVER_LETTER_PDF_NAME
    if letter_path.is_file():
        files[COVER_LETTER_FILE_KEY] = _file_payload(path=letter_path)
    return {'actions': actions, 'files': files, 'submit': settings.AUTOFILL_SUBMIT_ENABLED}


@attr.s(kw_only=True, auto_attribs=True)
class WaitingForm:
    company: str
    title: str
    job_url: str
    signed_link: str


@attr.s(kw_only=True, auto_attribs=True)
class Autofill:
    """Serve the data of the autofill extension and record what it reports.

    The store is opened for each write, because it is bound to its thread and the server uses many.
    """

    open_store: collections.abc.Callable[[], store.JobStore]
    waiting_jobs: collections.abc.Callable[[], list[models.Job]]
    notify: collections.abc.Callable[[str], None]
    record_lock: threading.Lock = attr.Factory(threading.Lock)

    def waiting_forms(self) -> list[WaitingForm]:
        """List the captcha forms that wait for the person and have their data, the best score first."""
        jobs = [
            job
            for job in self.waiting_jobs()
            if job.source in ats_forms.CAPTCHA_SOURCES and has_autofill_data(job_key=job.key)
        ]
        return [
            WaitingForm(
                company=job.company,
                title=job.title,
                job_url=job.apply_url,
                signed_link=phone_link.link_for(job_key=job.key),
            )
            for job in sorted(jobs, key=lambda job: job.score or 0, reverse=True)
        ]

    def fill_payload(self, job_key: str) -> dict | None:
        """Return the data for the extension, or None when the job is not a handed-over job with its plan and files."""
        job = self._find_job(job_key)
        return build_payload(job=job) if job is not None else None

    def form_link(self, job_key: str) -> str | None:
        """Return the form link with the address of the fill data, or None when the job is not handed over."""
        job = self._find_job(job_key)
        if job is None:
            return None
        page_url = ats_forms.form_url(job=job) or job.apply_url
        return phone_link.autofill_link(apply_url=page_url, signed_link=phone_link.link_for(job_key=job.key))

    def record_sent(self, job_key: str) -> bool:
        """Record that the person sent the form; a second call changes nothing. False for an unknown job."""
        with self.record_lock:
            job_store = self.open_store()
            try:
                if self._is_already_sent(job_store=job_store, job_key=job_key):
                    return True
                job = self._find_job(job_key)
                if job is None:
                    return False
                submit_command.record_sent_by_person(job=job, job_store=job_store)
            finally:
                job_store.close()
            # The person has the form in the browser tab, so the server does not need the files any more
            applications.delete_files(job_key=job.key)
            self.notify(SENT_MESSAGE_TEMPLATE.format(company=job.company, title=job.title))
        return True

    def skip(self, job_key: str) -> bool:
        """Remove the job for good: it is not sent and not picked again. False for an unknown job."""
        with self.record_lock:
            job_store = self.open_store()
            try:
                job = self._find_job(job_key)
                if job is None:
                    return False
                submit_command.record_skipped_by_person(job=job, job_store=job_store)
            finally:
                job_store.close()
            applications.delete_files(job_key=job.key)
        return True

    def _find_job(self, job_key: str) -> models.Job | None:
        return next((job for job in self.waiting_jobs() if job.key == job_key), None)

    def _is_already_sent(self, job_store: store.JobStore, job_key: str) -> bool:
        return any(
            application.job_key == job_key and application.status == models.ApplicationStatus.SENT
            for application in job_store.applications()
        )
