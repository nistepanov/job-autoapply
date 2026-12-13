import datetime
import json
import logging
import pathlib
import re
import shutil

import attr

from . import form_mapper, form_reader, models, pdf, settings, tailor

log = logging.getLogger(__name__)

NOT_ALPHANUMERIC = re.compile(r'[^a-z0-9]+')
NON_WORD_RUN = re.compile(r'\W+')
CV_PDF_NAME = 'cv.pdf'
COVER_LETTER_NAME = 'cover_letter.md'
COVER_LETTER_PDF_NAME = 'cover_letter.pdf'
FORM_PLAN_NAME = 'form_plan.json'
FORM_FIELDS_NAME = 'form_fields.json'
FORM_ANSWERS_NAME = 'form_answers.md'
CHECKED_VALUE = 'checked'
UPLOAD_NAME_PREFIXES = {CV_PDF_NAME: 'CV', COVER_LETTER_PDF_NAME: 'Cover_Letter'}


def files_dir(job_key: str) -> pathlib.Path:
    """Return the folder with the files of a job."""
    return settings.DATA_DIR / 'applications' / NOT_ALPHANUMERIC.sub('-', job_key.lower()).strip('-')


def upload_name(file_name: str) -> str:
    """Give the name of a file as employers see it, with the candidate name; other files keep their name."""
    prefix = UPLOAD_NAME_PREFIXES.get(file_name)
    candidate = NON_WORD_RUN.sub('_', settings.CANDIDATE_NAME).strip('_')
    if prefix is None or not candidate:
        return file_name
    return f'{prefix}_{candidate}.pdf'


def _job_description(job: models.Job) -> str:
    return (
        f'# {job.title}\n\n'
        f'- Company: {job.company}\n'
        f'- Title: {job.title}\n'
        f'- Location: {job.location}\n'
        f'- Apply URL: {job.apply_url}\n'
        f'- Score: {job.score}\n'
        f'- Reason: {job.reason}\n'
    )


def write_files(
    job: models.Job, tailored: tailor.Tailored, cv_renderer: pdf.CvRenderer, letter_renderer: pdf.CvRenderer
) -> pathlib.Path:
    """Write the CV, the cover letter, both as PDF too, and the job notes into a folder of the job."""
    job_dir = files_dir(job_key=job.key)
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / 'cv.md').write_text(tailored.cv_markdown, encoding='utf-8')
    (job_dir / COVER_LETTER_NAME).write_text(tailored.cover_letter, encoding='utf-8')
    (job_dir / 'job.md').write_text(_job_description(job=job), encoding='utf-8')
    cv_renderer.render(cv_markdown=tailored.cv_markdown, output_path=job_dir / CV_PDF_NAME)
    letter_renderer.render(cv_markdown=tailored.cover_letter, output_path=job_dir / COVER_LETTER_PDF_NAME)
    return job_dir


def save_form_plan(job_dir: pathlib.Path, plan: form_mapper.FormPlan) -> None:
    """Save the form plan, so the fill can use it later with no LLM call."""
    (job_dir / FORM_PLAN_NAME).write_text(json.dumps(attr.asdict(plan), indent=1), encoding='utf-8')


def load_form_plan(job_dir: pathlib.Path) -> form_mapper.FormPlan | None:
    """Return the saved form plan, or None when there is none or the file is broken."""
    path = job_dir / FORM_PLAN_NAME
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
        return form_mapper.FormPlan(
            actions=[
                form_mapper.FormAction(
                    field_id=action['field_id'], action=form_mapper.FieldAction(action['action']), value=action['value']
                )
                for action in raw['actions']
            ],
            unanswerable_required=list(raw['unanswerable_required']),
        )
    except (ValueError, KeyError, TypeError):
        return None


def save_form_fields(job_dir: pathlib.Path, fields: list[form_reader.FormField]) -> None:
    """Save the label and kind of every field, so another browser can find the planned fields on the same form."""
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / FORM_FIELDS_NAME).write_text(json.dumps([attr.asdict(field) for field in fields], indent=1), encoding='utf-8')


def load_form_fields(job_dir: pathlib.Path) -> dict[str, form_reader.FormField] | None:
    """Return the saved fields by field id, or None when there are none or the file is broken."""
    path = job_dir / FORM_FIELDS_NAME
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
        fields = [
            form_reader.FormField(
                field_id=item['field_id'],
                label=item['label'],
                kind=form_reader.FieldKind(item['kind']),
                required=item['required'],
                options=list(item['options']),
            )
            for item in raw
        ]
    except (ValueError, KeyError, TypeError):
        return None
    return {field.field_id: field for field in fields}


def _answer_text(action: form_mapper.FormAction) -> str:
    if action.action == form_mapper.FieldAction.UPLOAD_CV:
        return upload_name(file_name=CV_PDF_NAME)
    if action.action == form_mapper.FieldAction.UPLOAD_COVER_LETTER:
        return upload_name(file_name=COVER_LETTER_PDF_NAME)
    if action.action == form_mapper.FieldAction.CHECK:
        return CHECKED_VALUE
    if action.action == form_mapper.FieldAction.CHECK_OPTIONS:
        return ', '.join(action.value.split(form_mapper.OPTION_SEPARATOR))
    # One line per field: the line breaks of a long text become spaces
    return ' '.join(action.value.split())


def save_form_answers(job_dir: pathlib.Path, plan: form_mapper.FormPlan, fields: list[form_reader.FormField]) -> None:
    """Write what the plan puts in the form, one line per field, so the person can read it."""
    labels = {field.field_id: field.label or field.field_id for field in fields}
    lines = [f'{labels.get(action.field_id, action.field_id)}: {_answer_text(action=action)}' for action in plan.actions]
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / FORM_ANSWERS_NAME).write_text('\n'.join(lines) + '\n', encoding='utf-8')


def delete_files(job_key: str) -> None:
    """Delete the files folder of a job; a missing folder is fine and an error is logged, never raised."""
    try:
        shutil.rmtree(files_dir(job_key=job_key), ignore_errors=False)
    except FileNotFoundError:
        pass
    except OSError as error:
        log.warning("cannot delete job files job=%s error=%s", job_key, type(error).__name__)


def _newest_change(job_dir: pathlib.Path) -> datetime.datetime:
    times = [path.stat().st_mtime for path in job_dir.rglob('*') if path.is_file()] or [job_dir.stat().st_mtime]
    return datetime.datetime.fromtimestamp(max(times), tz=datetime.timezone.utc)


def delete_old_files(older_than: datetime.datetime) -> int:
    """Delete every job folder whose newest file is older than the given time; return how many were deleted."""
    root = settings.DATA_DIR / 'applications'
    if not root.is_dir():
        return 0
    deleted_count = 0
    for job_dir in root.iterdir():
        try:
            if job_dir.is_dir() and _newest_change(job_dir=job_dir) < older_than:
                shutil.rmtree(job_dir)
                deleted_count += 1
        except OSError as error:
            log.warning("cannot delete old job files folder=%s error=%s", job_dir.name, type(error).__name__)
    return deleted_count
