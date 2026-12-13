import datetime
import os

from job_autoapply import applications, form_mapper, form_reader, models, settings, tailor


def test_files_are_written_into_a_folder_named_from_the_job_key(tmp_path, fake_renderer, monkeypatch):
    """Checks the folder name and that the four files exist, with the job facts in the notes."""
    # given
    monkeypatch.setattr(settings, 'DATA_DIR', tmp_path)
    job = models.Job(
        source=models.SourceKind.GREENHOUSE,
        company='Acme Corp',
        external_id='42',
        title='Backend Engineer',
        location='Berlin',
        description='text',
        apply_url='https://example.com/42',
        score=85,
        reason='Good fit.',
    )
    tailored = tailor.Tailored(cv_markdown='# Jane', cover_letter='Dear team')

    # when
    files_dir = applications.write_files(job=job, tailored=tailored, cv_renderer=fake_renderer, letter_renderer=fake_renderer)

    # then
    assert files_dir == tmp_path / 'applications' / 'greenhouse-acme-corp-42'
    assert sorted(path.name for path in files_dir.iterdir()) == [
        'cover_letter.md',
        'cover_letter.pdf',
        'cv.md',
        'cv.pdf',
        'job.md',
    ]
    assert (files_dir / 'cv.md').read_text(encoding='utf-8') == '# Jane'
    job_notes = (files_dir / 'job.md').read_text(encoding='utf-8')
    assert 'https://example.com/42' in job_notes
    assert 'Score: 85' in job_notes
    assert 'Reason: Good fit.' in job_notes


def test_saved_form_plan_is_read_back_the_same(tmp_path):
    """Checks that the plan survives the file, so the fill can use it with no LLM call."""
    # given
    plan = form_mapper.FormPlan(
        actions=[
            form_mapper.FormAction(field_id='f0', action=form_mapper.FieldAction.FILL, value='Jane'),
            form_mapper.FormAction(field_id='f1', action=form_mapper.FieldAction.UPLOAD_CV),
        ],
        unanswerable_required=[],
    )

    # when
    applications.save_form_plan(job_dir=tmp_path, plan=plan)

    # then
    assert applications.load_form_plan(job_dir=tmp_path) == plan


def test_missing_or_broken_form_plan_file_gives_no_plan(tmp_path):
    """Checks that a damaged file is treated like no file, so the form is planned again."""
    # given
    (tmp_path / applications.FORM_PLAN_NAME).write_text('{"actions": [{"field_id": "f0"}]}', encoding='utf-8')

    # then
    assert applications.load_form_plan(job_dir=tmp_path) is None
    assert applications.load_form_plan(job_dir=tmp_path / 'other') is None


def _make_old(path, days: int) -> None:
    old = (datetime.datetime.now() - datetime.timedelta(days=days)).timestamp()
    for item in [*path.rglob('*'), path]:
        os.utime(item, (old, old))


def test_delete_files_removes_the_folder_and_ignores_a_missing_one(tmp_path, monkeypatch):
    """Checks the helper that frees the disk: it never raises, also when there is nothing to delete."""
    # given
    monkeypatch.setattr(settings, 'DATA_DIR', tmp_path)
    job_dir = applications.files_dir(job_key='ashby:globex:1')
    job_dir.mkdir(parents=True)
    (job_dir / 'cv.pdf').write_bytes(b'pdf')

    # when
    applications.delete_files(job_key='ashby:globex:1')
    applications.delete_files(job_key='ashby:globex:1')

    # then
    assert not job_dir.exists()


def test_only_folders_whose_newest_file_is_old_are_deleted(tmp_path, monkeypatch):
    """Checks the age rule: one fresh file keeps the whole folder."""
    # given
    monkeypatch.setattr(settings, 'DATA_DIR', tmp_path)
    old_dir = applications.files_dir(job_key='ashby:old:1')
    mixed_dir = applications.files_dir(job_key='ashby:mixed:2')
    new_dir = applications.files_dir(job_key='ashby:new:3')
    for job_dir in (old_dir, mixed_dir, new_dir):
        job_dir.mkdir(parents=True)
        (job_dir / 'cv.pdf').write_bytes(b'pdf')
        (job_dir / 'form.png').write_bytes(b'png')
    _make_old(old_dir, days=20)
    _make_old(mixed_dir, days=20)
    (mixed_dir / 'form.png').write_bytes(b'new screenshot')
    cutoff = datetime.datetime.now(tz=datetime.timezone.utc) - datetime.timedelta(days=14)

    # when
    deleted_count = applications.delete_old_files(older_than=cutoff)

    # then
    assert (deleted_count, old_dir.exists(), mixed_dir.exists(), new_dir.exists()) == (1, False, True, True)


def test_answers_file_keeps_a_long_text_on_one_line_and_joins_picked_options_with_commas(tmp_path):
    """Checks that a letter with line breaks stays one readable line, and only picked options get commas."""
    # given
    fields = [
        form_reader.FormField(field_id='f0', label='Cover letter', kind=form_reader.FieldKind.TEXTAREA, required=False),
        form_reader.FormField(field_id='f1', label='Skills', kind=form_reader.FieldKind.CHECKBOX, required=False),
    ]
    plan = form_mapper.FormPlan(
        actions=[
            form_mapper.FormAction(field_id='f0', action=form_mapper.FieldAction.FILL, value='Dear Team,\n\nI built it.'),
            form_mapper.FormAction(field_id='f1', action=form_mapper.FieldAction.CHECK_OPTIONS, value='Python\nGo'),
        ],
        unanswerable_required=[],
    )

    # when
    applications.save_form_answers(job_dir=tmp_path, plan=plan, fields=fields)

    # then
    assert (tmp_path / applications.FORM_ANSWERS_NAME).read_text(encoding='utf-8') == (
        'Cover letter: Dear Team, I built it.\nSkills: Python, Go\n'
    )


def test_upload_names_carry_the_candidate_name(monkeypatch):
    """Checks that employers see the CV and the cover letter with the name of the person."""
    # given
    monkeypatch.setattr(settings, 'CANDIDATE_NAME', 'Jane Doe')

    # when
    names = [applications.upload_name(file_name=applications.CV_PDF_NAME), applications.upload_name(file_name=applications.COVER_LETTER_PDF_NAME)]

    # then
    assert names == ['CV_Jane_Doe.pdf', 'Cover_Letter_Jane_Doe.pdf']


def test_upload_names_stay_the_same_without_a_candidate_name(monkeypatch):
    """Checks that an empty setting keeps the file names on disk."""
    # given
    monkeypatch.setattr(settings, 'CANDIDATE_NAME', '')

    # when
    names = [applications.upload_name(file_name=applications.CV_PDF_NAME), applications.upload_name(file_name=applications.COVER_LETTER_PDF_NAME)]

    # then
    assert names == ['cv.pdf', 'cover_letter.pdf']


def test_upload_name_of_another_file_stays_the_same(monkeypatch):
    """Checks that only the CV and the cover letter are renamed."""
    # given
    monkeypatch.setattr(settings, 'CANDIDATE_NAME', 'Jane Doe')

    # when
    name = applications.upload_name(file_name='form.png')

    # then
    assert name == 'form.png'


def test_candidate_name_with_extra_spaces_and_punctuation_becomes_one_clean_word_chain(monkeypatch):
    """Checks that runs of spaces and punctuation give one underscore and none at the ends."""
    # given
    monkeypatch.setattr(settings, 'CANDIDATE_NAME', " Jane  O'Doe ")

    # when
    name = applications.upload_name(file_name=applications.CV_PDF_NAME)

    # then
    assert name == 'CV_Jane_O_Doe.pdf'
