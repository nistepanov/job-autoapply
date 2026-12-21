import pathlib

import pytest

from job_autoapply import browser, form_browser, form_mapper, form_reader, settings

pytestmark = pytest.mark.chromium


@pytest.fixture
def opener():
    lazy_browser = browser.LazyBrowser()
    yield form_browser.ChromiumFormOpener(browser=lazy_browser, is_form_host=lambda hostname: True)
    lazy_browser.close()


def _fill(field_id: str, value: str = '') -> form_mapper.FormAction:
    return form_mapper.FormAction(field_id=field_id, action=form_mapper.FieldAction.FILL, value=value)


def test_greenhouse_like_form_is_read_with_labels_kinds_required_flags_and_options(opener, form_server):
    """Checks the generic reader: label sources, field kinds, required flags and options of a classic form."""
    # when
    with opener.open_form(url=form_server.url('greenhouse_like.html')) as session:
        fields = session.read_fields()

    # then
    kind = form_reader.FieldKind
    assert [(field.label, field.kind, field.required, field.options) for field in fields] == [
        ('First Name *', kind.TEXT, True, []),
        ('Last Name *', kind.TEXT, True, []),
        ('Email *', kind.TEXT, True, []),
        ('Phone', kind.TEXT, False, []),
        ('Resume/CV *', kind.FILE, True, []),
        ('Cover Letter', kind.TEXTAREA, False, []),
        ('Country', kind.SELECT, False, ['Germany', 'France']),
        ('Are you legally authorized to work here? *', kind.RADIO, True, ['Yes', 'No']),
        ('I agree to the privacy notice', kind.CHECKBOX, False, []),
    ]


def test_ashby_like_form_is_read_from_wrapping_labels_and_aria_attributes(opener, form_server):
    """Checks the other label styles: a wrapping label, aria-labelledby, aria-label and a hidden file input."""
    # when
    with opener.open_form(url=form_server.url('ashby_like.html')) as session:
        fields = session.read_fields()

    # then
    assert [(field.label, field.kind, field.required) for field in fields] == [
        ('Full name', form_reader.FieldKind.TEXT, True),
        ('Email', form_reader.FieldKind.TEXT, True),
        ('Why do you want to work here?', form_reader.FieldKind.TEXTAREA, True),
        ('Resume', form_reader.FieldKind.FILE, False),
    ]


def test_filled_form_is_posted_with_values_and_the_uploaded_cv(opener, form_server, tmp_path):
    """Checks filling of every field type and the upload; the post shows what the form really held."""
    # given
    cv_path = tmp_path / 'cv.pdf'
    cv_path.write_bytes(b'%PDF fake')
    action = form_mapper.FieldAction
    plan = form_mapper.FormPlan(
        actions=[
            _fill('f0', 'Jane'),
            _fill('f1', 'Doe'),
            _fill('f2', 'jane@example.com'),
            form_mapper.FormAction(field_id='f4', action=action.UPLOAD_CV),
            _fill('f5', 'Dear team'),
            form_mapper.FormAction(field_id='f6', action=action.SELECT, value='France'),
            form_mapper.FormAction(field_id='f7', action=action.SELECT, value='No'),
            form_mapper.FormAction(field_id='f8', action=action.CHECK),
        ],
        unanswerable_required=[],
    )

    # when
    with opener.open_form(url=form_server.url('greenhouse_like.html')) as session:
        session.read_fields()
        session.fill(plan=plan, cv_path=cv_path, cover_letter_path=None)
        outcome = session.submit()

    # then
    assert outcome == form_browser.SubmitOutcome.SENT
    [body] = form_server.posts
    for expected in (b'Jane', b'jane@example.com', b'Dear team', b'filename="cv.pdf"', b'%PDF fake', b'fr', b'no', b'on'):
        assert expected in body


def test_screenshot_of_the_whole_page_is_saved(opener, form_server, tmp_path):
    """Checks that the screenshot file exists and is a PNG."""
    # when
    with opener.open_form(url=form_server.url('greenhouse_like.html')) as session:
        session.screenshot(path=tmp_path / 'form.png')

    # then
    assert (tmp_path / 'form.png').read_bytes().startswith(b'\x89PNG')


@pytest.mark.parametrize(('name', 'expected'), [('greenhouse_like.html', False), ('captcha.html', True)])
def test_visible_captcha_frame_is_found_but_an_invisible_badge_is_not(opener, form_server, name, expected):
    """Checks the captcha guard: a challenge frame stops the job, the badge of an invisible one does not."""
    # when
    with opener.open_form(url=form_server.url(name)) as session:
        actual = session.has_captcha()

    # then
    assert actual == expected


def test_submit_without_a_confirmation_is_reported(opener, form_server, monkeypatch):
    """Checks that a page without a success sign is not counted as sent."""
    # given
    monkeypatch.setattr(form_browser, 'CONFIRMATION_TIMEOUT_MS', 1000)

    # when
    with opener.open_form(url=form_server.url('no_confirmation.html')) as session:
        outcome = session.submit()

    # then
    assert outcome == form_browser.SubmitOutcome.NO_CONFIRMATION


def test_page_that_never_shows_a_form_is_a_form_error(opener, form_server, monkeypatch):
    """Checks that a missing form fails clearly instead of hanging."""
    # given
    monkeypatch.setattr(form_browser, 'FORM_APPEARS_TIMEOUT_MS', 500)

    # when / then
    with pytest.raises(form_browser.FormError):
        with opener.open_form(url=form_server.url('empty.html')):
            pass


def test_page_on_a_host_that_is_not_an_ats_is_not_a_form(form_server):
    """Checks that a redirect to a foreign site never gets our answers typed in."""
    # given
    lazy_browser = browser.LazyBrowser()
    opener = form_browser.ChromiumFormOpener(browser=lazy_browser)

    # when / then
    try:
        with pytest.raises(form_browser.NotAnAtsFormError):
            with opener.open_form(url=form_server.url('greenhouse_like.html')):
                pass
    finally:
        lazy_browser.close()


def test_page_without_a_file_input_is_not_a_form(opener, form_server):
    """Checks that a page of an ATS host without a resume upload, such as a job list, is not filled."""
    # when / then
    with pytest.raises(form_browser.NotAnAtsFormError):
        with opener.open_form(url=form_server.url('no_file_input.html')):
            pass


def test_required_dummy_input_of_a_select_is_not_an_unlabeled_field(opener, form_server):
    """Checks that the hidden helper input behind a React select is skipped, so it is not an unanswerable field."""
    # when
    with opener.open_form(url=form_server.url('greenhouse_unlabeled_required.html')) as session:
        fields = session.read_fields()

    # then
    kind = form_reader.FieldKind
    assert [(field.label, field.kind, field.required) for field in fields] == [
        ('First Name*', kind.TEXT, True),
        ('Last Name*', kind.TEXT, True),
        ('Email*', kind.TEXT, True),
        ('Country*', kind.TEXT, True),
        ('Phone*', kind.TEXT, True),
        ('Location (City)*', kind.TEXT, True),
        ('Resume/CV*', kind.FILE, True),
        ('Cover Letter', kind.FILE, False),
        ('LinkedIn Profile', kind.TEXT, False),
    ]


def test_questions_of_a_greenhouse_form_are_read_with_their_text_and_checkboxes_are_grouped(opener, form_server):
    """Checks the real question form: every field has a label and the checkbox group has its legend and options."""
    # when
    with opener.open_form(url=form_server.url('greenhouse_questions.html')) as session:
        fields = session.read_fields()

    # then
    assert [field.label for field in fields if not field.label] == []
    [group] = [field for field in fields if field.kind == form_reader.FieldKind.CHECKBOX_GROUP]
    assert group.label == 'Select your preferred programming language. *'
    assert group.required is True
    assert group.options[:3] == ['Javascript', 'Python', 'React']
    assert 'Other' in group.options
    labels = [field.label for field in fields]
    assert 'Are you legally authorised to work in the United Kingdom?*' in labels
    assert 'Applicant Privacy Acknowledgement *' in labels
    assert not any(label in group.options for label in labels)
    assert [field.label for field in fields if field.kind == form_reader.FieldKind.FILE] == ['Resume/CV*', 'Cover Letter']


def test_menu_options_and_checkbox_group_are_read_and_filled(opener, form_server, tmp_path):
    """Checks a combobox with a menu and a checkbox group whose question is in a plain div, read and filled."""
    # given
    cv_path = tmp_path / 'cv.pdf'
    cv_path.write_bytes(b'%PDF fake')
    action = form_mapper.FieldAction

    # when
    with opener.open_form(url=form_server.url('menu_and_group.html')) as session:
        fields = session.read_fields()
        plan = form_mapper.FormPlan(
            actions=[
                form_mapper.FormAction(field_id='f0', action=action.SELECT, value='Paris'),
                form_mapper.FormAction(field_id='f1', action=action.CHECK_OPTIONS, value='Python\nGo'),
                form_mapper.FormAction(field_id='f2', action=action.UPLOAD_CV),
            ],
            unanswerable_required=[],
        )
        session.fill(plan=plan, cv_path=cv_path, cover_letter_path=None)
        session.submit()

    # then
    kind = form_reader.FieldKind
    assert [(field.label, field.kind, field.options) for field in fields] == [
        ('Home city *', kind.SELECT, ['Berlin', 'Paris']),
        ('Which of these technologies have you used? *', kind.CHECKBOX_GROUP, ['Python', 'Java', 'Go']),
        ('Resume/CV *', kind.FILE, []),
    ]
    [body] = form_server.posts
    assert b'name="city"\r\n\r\nParis' in body
    assert b'name="skills"\r\n\r\npython' in body
    assert b'name="skills"\r\n\r\ngo' in body
    assert b'name="skills"\r\n\r\njava' not in body


def test_page_answered_with_404_raises_job_closed_error(opener, form_server):
    """Checks that a closed job (HTTP 404) is told apart from a slow or broken form."""
    # when / then
    with pytest.raises(form_browser.JobClosedError):
        with opener.open_form(url=form_server.url('closed.html')):
            pass


def test_checkboxes_with_own_names_inside_one_group_are_read_as_one_question(opener, form_server, tmp_path):
    """Checks a Workable question whose boxes have different names: one group with the question, filled by option."""
    # given
    action = form_mapper.FieldAction

    # when
    with opener.open_form(url=form_server.url('workable_checkbox_group.html')) as session:
        fields = session.read_fields()
        plan = form_mapper.FormPlan(
            actions=[form_mapper.FormAction(field_id='f0', action=action.CHECK_OPTIONS, value='Javascript')],
            unanswerable_required=[],
        )
        session.fill(plan=plan, cv_path=tmp_path / 'cv.pdf', cover_letter_path=None)
        session.submit()

    # then
    kind = form_reader.FieldKind
    question = (
        'Legacy Mindset: In addition to Python, which of the following languages have you worked with '
        'in a professional production environment?'
    )
    assert [(field.label, field.kind, field.required, field.options) for field in fields] == [
        (question, kind.CHECKBOX_GROUP, True, ['PHP', 'Javascript', 'Perl', 'None of the above - Other']),
        ('Resume', kind.FILE, False, []),
    ]
    [body] = form_server.posts
    assert b'name="6256479"' in body
    assert b'name="6256478"' not in body
    assert b'name="6256480"' not in body
    assert b'name="6256481"' not in body


def test_select_without_a_label_element_is_named_by_the_question_next_to_it_not_by_its_options(opener, form_server):
    """Checks a Lever select whose question is in a sibling block: the options text must not become the label."""
    # when
    with opener.open_form(url=form_server.url('lever_custom_select.html')) as session:
        fields = session.read_fields()

    # then
    kind = form_reader.FieldKind
    question = 'Are you currently authorized to work for any employer in the country outlined for this job?✱'
    assert [(field.label, field.kind, field.required, field.options) for field in fields] == [
        ('Which location are you applying for? ✱', kind.SELECT, True, ['Flexible - Serbia', 'Flexible, Spain']),
        ('Resume/CV ✱', kind.FILE, True, []),
        (question, kind.SELECT, True, ['Yes', 'No']),
    ]


def test_consent_checkboxes_in_a_fieldset_section_with_other_controls_stay_plain_checkboxes(opener, form_server):
    """Checks that a section holding a text input does not turn its separate consent boxes into one group."""
    # when
    with opener.open_form(url=form_server.url('fieldset_section_with_consents.html')) as session:
        fields = session.read_fields()

    # then
    kind = form_reader.FieldKind
    assert [(field.label, field.kind) for field in fields] == [
        ('Full name', kind.TEXT),
        ('I accept the terms', kind.CHECKBOX),
        ('Send me the newsletter', kind.CHECKBOX),
        ('Resume', kind.FILE),
    ]


def test_yes_no_buttons_are_read_as_one_choice_field_and_the_helper_checkbox_is_skipped(opener, form_server):
    """Checks that Ashby-style Yes / No buttons become one required choice field with the question as its label."""
    # when
    with opener.open_form(url=form_server.url('ashby_yes_no_buttons.html')) as session:
        fields = session.read_fields()

    # then
    kind = form_reader.FieldKind
    groups = [field for field in fields if field.kind == kind.BUTTON_GROUP]
    assert [(group.label, group.required, group.options) for group in groups] == [
        (
            'Will you require sponsorship or transfer of sponsorship to obtain or extend your right to work in the United States?',
            True,
            ['Yes', 'No'],
        ),
        (
            'Do you have experience working as a Backend Engineer on projects involving Artificial Intelligence and Machine Learning?',
            True,
            ['Yes', 'No'],
        ),
        ('By selecting Yes, I am consenting to the use of AI for evaluating my candidacy.', True, ['Yes', 'No']),
    ]
    assert kind.CHECKBOX not in [field.kind for field in fields]
    assert [field.label for field in fields if field.kind == kind.TEXT and field.required] == [
        'Name',
        'Email',
        'LinkedIn Profile or GitHub',
    ]


def test_yes_no_button_is_clicked_and_checked_as_selected(opener, form_server):
    """Checks that choosing an option clicks its button, and the field counts as filled only then."""
    # given
    action = form_mapper.FieldAction

    # when
    with opener.open_form(url=form_server.url('ashby_yes_no_buttons.html')) as session:
        fields = session.read_fields()
        [first_group] = [field for field in fields if field.kind == form_reader.FieldKind.BUTTON_GROUP][:1]
        plan = form_mapper.FormPlan(
            actions=[form_mapper.FormAction(field_id=first_group.field_id, action=action.SELECT, value='No')],
            unanswerable_required=[],
        )
        session.fill(plan=plan, cv_path=None, cover_letter_path=None)
        missing = session.missing_required()
        pressed = session._page.locator('button[aria-pressed=true]').all_inner_texts()

    # then
    assert pressed == ['No']
    assert first_group.label not in missing
    assert len(missing) == len([field for field in fields if field.required]) - 1


def test_location_combobox_is_typed_and_the_option_with_the_city_is_picked(opener, form_server):
    """Checks the async combobox: options appear after typing, and the first one that has the city is clicked."""
    # given
    action = form_mapper.FieldAction

    # when
    with opener.open_form(url=form_server.url('ashby_location_combobox.html')) as session:
        fields = session.read_fields()
        [location] = [field for field in fields if field.label == 'Location']
        plan = form_mapper.FormPlan(
            actions=[form_mapper.FormAction(field_id=location.field_id, action=action.FILL, value='Berlin, Germany')],
            unanswerable_required=[],
        )
        session.fill(plan=plan, cv_path=None, cover_letter_path=None)
        typed = session._page.locator('input[role=combobox]').input_value()
        missing = session.missing_required()

    # then
    assert (location.kind, location.required) == (form_reader.FieldKind.TEXT, True)
    assert typed == 'Berlin, Germany'
    assert 'Location' not in missing


def test_searchable_select_is_read_as_a_select_with_the_options_it_shows_first(opener, form_server):
    """Checks that a list which searches after typing is marked, so its first options are not taken for all of them."""
    # when
    with opener.open_form(url=form_server.url('greenhouse_school_select.html')) as session:
        [school] = [field for field in session.read_fields() if field.label == 'School*']

    # then
    assert (school.kind, school.options, school.searchable) == (
        form_reader.FieldKind.SELECT,
        ['Aalto University', 'Acadia University'],
        True,
    )


@pytest.mark.parametrize(
    ('answer', 'picked'),
    [
        ('Delft University of Technology', 'Delft University of Technology'),
        ('Atlantis Institute of Technology', 'Other'),
    ],
)
def test_searchable_select_finds_the_answer_by_search_or_picks_other(opener, form_server, monkeypatch, answer, picked):
    """Checks that a school past the first options is found by typing, and a school the list lacks gets "Other"."""
    # given
    monkeypatch.setattr(form_browser, 'OPTIONS_APPEAR_TIMEOUT_MS', 1500)

    # when
    with opener.open_form(url=form_server.url('greenhouse_school_select.html')) as session:
        [school] = [field for field in session.read_fields() if field.label == 'School*']
        plan = form_mapper.FormPlan(
            actions=[form_mapper.FormAction(field_id=school.field_id, action=form_mapper.FieldAction.SELECT, value=answer)],
            unanswerable_required=[],
        )
        session.fill(plan=plan, cv_path=None, cover_letter_path=None)
        shown = session._page.locator('#school-value').inner_text()
        missing = session.missing_required()

    # then
    assert shown == picked
    assert 'School*' not in missing


def test_location_combobox_without_a_matching_option_stays_unanswered(opener, form_server, monkeypatch):
    """Checks that a city the page does not offer leaves the required field empty, so the job is not sent."""
    # given
    monkeypatch.setattr(form_browser, 'OPTIONS_APPEAR_TIMEOUT_MS', 1000)
    action = form_mapper.FieldAction

    # when
    with opener.open_form(url=form_server.url('ashby_location_combobox.html')) as session:
        fields = session.read_fields()
        [location] = [field for field in fields if field.label == 'Location']
        plan = form_mapper.FormPlan(
            actions=[form_mapper.FormAction(field_id=location.field_id, action=action.FILL, value='Atlantis, Nowhere')],
            unanswerable_required=[],
        )
        session.fill(plan=plan, cv_path=None, cover_letter_path=None)
        missing = session.missing_required()

    # then
    assert 'Location' in missing


def test_field_that_cannot_be_filled_does_not_fail_the_whole_form(opener, form_server, monkeypatch):
    """Checks that a menu option that is not on the page leaves only that field empty and the other fields filled."""
    # given
    monkeypatch.setattr(form_browser, 'FIELD_TIMEOUT_MS', 500)
    action = form_mapper.FieldAction

    # when
    with opener.open_form(url=form_server.url('menu_and_group.html')) as session:
        session.read_fields()
        plan = form_mapper.FormPlan(
            actions=[
                form_mapper.FormAction(field_id='f0', action=action.SELECT, value='Tokyo'),
                form_mapper.FormAction(field_id='f1', action=action.CHECK_OPTIONS, value='Python'),
            ],
            unanswerable_required=[],
        )
        session.fill(plan=plan, cv_path=None, cover_letter_path=None)
        missing = session.missing_required()

    # then
    assert missing == ['Home city *', 'Resume/CV *']


@pytest.mark.parametrize(
    ('name', 'expected'),
    [
        ('invalid_after_submit.html', form_browser.SubmitOutcome.INVALID),
        ('captcha_after_submit.html', form_browser.SubmitOutcome.CAPTCHA),
    ],
)
def test_validation_message_and_captcha_after_the_click_are_told_apart(opener, form_server, monkeypatch, name, expected):
    """Checks that a refusal of the form and a challenge are not mixed with a missing confirmation."""
    # given
    monkeypatch.setattr(form_browser, 'CONFIRMATION_TIMEOUT_MS', 3000)

    # when
    with opener.open_form(url=form_server.url(name)) as session:
        outcome = session.submit()

    # then
    assert outcome == expected


@pytest.mark.parametrize(
    ('name', 'expected_choice'),
    [
        ('cookie_banner_deny.html', 'deny'),
        ('cookie_banner_accept_and_close.html', 'closed'),
        ('cookie_banner_accept_only.html', None),
    ],
)
def test_cookie_notice_is_denied_or_closed_and_never_accepted(opener, form_server, name, expected_choice):
    """Checks that Deny wins, a close button is the second choice, and Accept is never clicked."""
    # when
    with opener.open_form(url=form_server.url(name)) as session:
        session.dismiss_cookie_banner()
        choice = session._page.evaluate('document.body.dataset.choice || null')

    # then
    assert choice == expected_choice


def test_submit_clicks_the_visible_button_when_a_hidden_captcha_button_comes_first(opener, form_server):
    """Checks that a hidden submit button kept for a captcha is skipped, so the real button is clicked."""
    # when
    with opener.open_form(url=form_server.url('hidden_captcha_submit.html')) as session:
        outcome = session.submit()

    # then
    assert outcome == form_browser.SubmitOutcome.SENT


def test_location_search_types_the_city_and_picks_the_option_with_the_country_from_its_own_list(opener, form_server):
    """Checks that a city search box gets only the city, ignores another open menu, and prefers the right country."""
    # when
    with opener.open_form(url=form_server.url('two_menus_location.html')) as session:
        fields = session.read_fields()
        [location] = [field for field in fields if field.label == 'Location (City)']
        session.fill(
            plan=form_mapper.FormPlan(
                actions=[
                    form_mapper.FormAction(
                        field_id=location.field_id, action=form_mapper.FieldAction.FILL, value='Paris, France'
                    )
                ],
                unanswerable_required=[],
            ),
            cv_path=pathlib.Path('cv.pdf'),
            cover_letter_path=None,
        )
        typed = session._page.locator('#candidate-location').input_value()

    # then
    assert typed == 'Paris, Ile-de-France, France'


def test_workable_form_is_read_with_its_questions_radios_and_the_consent_box(opener, form_server):
    """Checks the generic reader on a saved Workable page: text fields, the file input, yes/no radios and a consent box."""
    # when
    with opener.open_form(url=form_server.url('workable_apply.html')) as session:
        fields = session.read_fields()

    # then
    kind = form_reader.FieldKind
    assert [(field.label, field.kind, field.required) for field in fields][:5] == [
        ('*First name', kind.TEXT, True),
        ('*Last name', kind.TEXT, True),
        ('*Email', kind.TEXT, True),
        ('Phone', kind.TEXT, False),
        ('Resume Choose file', kind.FILE, True),
    ]
    yes_no = [field for field in fields if field.kind == kind.RADIO]
    assert len(yes_no) == 4
    assert all(field.options == ['YES', 'NO'] for field in yes_no)
    assert fields[-1].kind == kind.CHECKBOX


def test_workable_form_is_filled_and_posted_with_the_cv(opener, form_server, tmp_path):
    """Checks fill, upload and the click on a saved Workable page; the post shows what the form held."""
    # given
    cv_path = tmp_path / 'cv.pdf'
    cv_path.write_bytes(b'%PDF fake')
    plan = form_mapper.FormPlan(
        actions=[
            _fill('f0', 'Jane'),
            _fill('f1', 'Doe'),
            _fill('f2', 'jane@example.com'),
            form_mapper.FormAction(field_id='f4', action=form_mapper.FieldAction.UPLOAD_CV),
            _fill('f5', 'https://github.com/jane'),
            _fill('f6', 'https://linkedin.com/in/jane'),
            _fill('f15', 'My answer'),
            _fill('f16', 'My contributions'),
        ],
        unanswerable_required=[],
    )

    # when
    with opener.open_form(url=form_server.url('workable_apply.html')) as session:
        session.read_fields()
        session.dismiss_cookie_banner()
        session.fill(plan=plan, cv_path=cv_path, cover_letter_path=None)
        # The saved page has no scripts; the browser would block the post on the radio questions of the real form
        session._page.evaluate("document.querySelectorAll('[required]').forEach((element) => element.removeAttribute('required'))")
        outcome = session.submit()

    # then
    assert outcome == form_browser.SubmitOutcome.SENT
    [body] = form_server.posts
    for expected in (b'Jane', b'Doe', b'jane@example.com', b'filename="cv.pdf"', b'%PDF fake', b'My answer'):
        assert expected in body


def test_workable_cookie_notice_is_declined(opener, form_server):
    """Checks that the cookie notice of a saved Workable page is closed with Decline all, never with Accept all."""
    # when
    with opener.open_form(url=form_server.url('workable_apply.html')) as session:
        session._page.evaluate(
            "document.addEventListener('click', (event) => { document.body.dataset.clicked = event.target.closest('button').dataset.ui; })"
        )
        session.dismiss_cookie_banner()
        clicked = session._page.evaluate('document.body.dataset.clicked || null')

    # then
    assert clicked == 'cookie-consent-decline'


def test_workable_confirmation_shown_in_the_page_without_a_new_address_is_sent(opener, form_server):
    """Checks that the text Workable shows after sending, with no change of the address, counts as sent."""
    # when
    with opener.open_form(url=form_server.url('workable_success_in_page.html')) as session:
        outcome = session.submit()

    # then
    assert outcome == form_browser.SubmitOutcome.SENT


@pytest.mark.parametrize(
    ('name', 'expected'), [('workable_turnstile_hidden.html', False), ('workable_turnstile_visible.html', True)]
)
def test_turnstile_frame_is_a_captcha_only_when_it_is_visible(opener, form_server, name, expected):
    """Checks that the invisible Cloudflare check in a hidden container is no blocker, and a visible one is."""
    # when
    with opener.open_form(url=form_server.url(name)) as session:
        actual = session.has_captcha()

    # then
    assert actual == expected


def test_turnstile_challenge_shown_after_the_click_is_a_captcha(opener, form_server, monkeypatch):
    """Checks that a challenge that appears after the click is told apart from a missing confirmation."""
    # given
    monkeypatch.setattr(form_browser, 'CONFIRMATION_TIMEOUT_MS', 3000)

    # when
    with opener.open_form(url=form_server.url('workable_turnstile_after_submit.html')) as session:
        outcome = session.submit()

    # then
    assert outcome == form_browser.SubmitOutcome.CAPTCHA


@pytest.mark.parametrize(
    ('name', 'expected'),
    [
        ('turnstile_closed_shadow_hidden.html', False),
        ('turnstile_empty_container.html', False),
        ('recaptcha_invisible_badge.html', False),
        ('turnstile_container_with_response_input_visible.html', True),
    ],
)
def test_widget_container_is_a_captcha_only_when_it_has_a_visible_size(opener, form_server, name, expected):
    """Checks that a hidden, empty or invisible-badge container is no blocker, and a sized one is."""
    # when
    with opener.open_form(url=form_server.url(name)) as session:
        actual = session.has_captcha()

    # then
    assert actual == expected


def test_turnstile_in_a_closed_shadow_root_shown_after_the_click_is_a_captcha(opener, form_server, monkeypatch):
    """A hidden response field must not cause a timeout or trigger a solver screenshot."""
    # given
    monkeypatch.setattr(form_browser, 'CONFIRMATION_TIMEOUT_MS', 3000)
    monkeypatch.setattr(settings, 'CAPTCHA_SOLVER', 'local')

    def unexpected_screenshot(path):
        pytest.fail(f"unexpected screenshot during submission: {path}")

    # when
    with opener.open_form(url=form_server.url('turnstile_closed_shadow_after_submit.html')) as session:
        monkeypatch.setattr(session, 'screenshot', unexpected_screenshot)
        outcome = session.submit()

    # then
    assert outcome == form_browser.SubmitOutcome.CAPTCHA


def test_assisted_submit_clicks_only_after_the_person_solved_the_captcha(opener, form_server, monkeypatch):
    """Checks that a visible captcha is waited for before the click, so the form is not sent with an empty answer."""
    # given
    monkeypatch.setattr(settings, 'ASSIST_WAIT_SECONDS', 20)

    # when
    with opener.open_form(url=form_server.url('captcha_solved_before_click.html')) as session:
        outcome = session.submit(assisted=True)

    # then
    assert outcome == form_browser.SubmitOutcome.SENT


def test_assisted_submit_does_not_click_when_the_captcha_stays_unsolved(opener, form_server, monkeypatch):
    """Checks that the wait ends with no click and no confirmation when nobody solves the captcha."""
    # given
    monkeypatch.setattr(settings, 'ASSIST_WAIT_SECONDS', 1)

    # when
    with opener.open_form(url=form_server.url('captcha_never_solved.html')) as session:
        outcome = session.submit(assisted=True)
        form_is_still_there = session.has_captcha()

    # then
    assert (outcome, form_is_still_there) == (form_browser.SubmitOutcome.NO_CONFIRMATION, True)


def test_form_without_a_fixed_viewport_takes_the_window_width(form_server):
    """Checks that a page opened with no viewport is as wide as the window, not the default viewport."""
    # given
    window_width = 500
    lazy_browser = browser.LazyBrowser(args=[f'--window-size={window_width},700'])
    opener = form_browser.ChromiumFormOpener(
        browser=lazy_browser, is_form_host=lambda hostname: True, viewport=None
    )

    # when
    try:
        with opener.open_form(url=form_server.url('greenhouse_like.html')) as session:
            inner_width = session._page.evaluate('window.innerWidth')
    finally:
        lazy_browser.close()

    # then
    assert inner_width == window_width


def test_teamtailor_form_is_read_with_its_visible_fields_and_two_file_inputs_and_no_hidden_input(opener, form_server):
    """Checks the generic reader on a saved Teamtailor page: visible fields and uploads are found, hidden inputs are not."""
    # when
    with opener.open_form(url=form_server.url('teamtailor_apply.html')) as session:
        fields = session.read_fields()

    # then
    kind = form_reader.FieldKind
    labels = {field.label: field for field in fields}
    assert labels['First name*Required'].kind == kind.TEXT
    assert labels['Email*Required'].kind == kind.TEXT
    assert (labels['Upload resume*Required'].kind, labels['Upload resume*Required'].required) == (kind.FILE, True)
    assert labels['Additional files'].kind == kind.FILE
    assert [field.kind for field in fields].count(kind.FILE) == 2
    hidden_names = ('authenticity_token', 'verify_token', 'city', 'ctoken')
    assert not any(name in field.label for field in fields for name in hidden_names)


def test_teamtailor_form_is_filled_and_the_hidden_anti_spam_fields_stay_as_they_were(opener, form_server, tmp_path):
    """Checks that the fill types into the planned fields and uploads the CV, and never writes into a hidden input."""
    # given
    cv_path = tmp_path / 'cv.pdf'
    cv_path.write_bytes(b'%PDF fake')
    plan = form_mapper.FormPlan(
        actions=[
            _fill('f10', 'Jane'),
            _fill('f11', 'Doe'),
            _fill('f12', 'jane@example.com'),
            form_mapper.FormAction(field_id='f14', action=form_mapper.FieldAction.UPLOAD_CV),
            _fill('f16', 'My letter'),
        ],
        unanswerable_required=[],
    )

    # when
    with opener.open_form(url=form_server.url('teamtailor_apply.html')) as session:
        session.read_fields()
        session.fill(plan=plan, cv_path=cv_path, cover_letter_path=None)
        page = session._page
        values = [
            page.locator('#candidate_first_name').input_value(),
            page.locator('#candidate_last_name').input_value(),
            page.locator('#candidate_email').input_value(),
            page.locator('textarea').input_value(),
        ]
        uploaded = page.locator('input[type=file]').first.evaluate('element => element.files[0].name')
        hidden_values = [page.locator(f'#{name}').input_value() for name in ('verify_token', 'ctoken')]

    # then
    assert values == ['Jane', 'Doe', 'jane@example.com', 'My letter']
    assert uploaded == 'cv.pdf'
    assert hidden_values == ['token', '']


def test_label_text_marks_a_field_required_when_the_form_has_no_required_attribute(opener, form_server):
    """Checks a trailing star, "(required)" and a trailing "Required" word; a question that only contains the word is not required."""
    # when
    with opener.open_form(url=form_server.url('required_label_text.html')) as session:
        fields = session.read_fields()

    # then
    assert [(field.label, field.required) for field in fields][:5] == [
        ('Email (required)', True),
        ('Phone *', True),
        ('Last nameRequired', True),
        ('Nickname', False),
        ('Is a work permit required for you?', False),
    ]


def test_teamtailor_fields_labelled_required_are_required(opener, form_server):
    """Checks that the saved Teamtailor form, which has no required attributes, still gives its required flags."""
    # when
    with opener.open_form(url=form_server.url('teamtailor_apply.html')) as session:
        fields = session.read_fields()

    # then
    required = {field.label for field in fields if field.required}
    optional = {field.label for field in fields if not field.required}
    assert {'First name*Required', 'Last name*Required', 'Email*Required', 'Phone*Required', 'Upload resume*Required'} <= required
    assert {'Cover letter', 'Additional files'} <= optional


def test_page_with_a_hidden_input_first_opens_and_is_read_without_the_cookie_notice_and_search_box(opener, form_server):
    """Checks that opening waits for a visible field, and that the cookie notice and the phone country search are not fields."""
    # when
    with opener.open_form(url=form_server.url('cookie_banner_and_hidden_first.html')) as session:
        fields = session.read_fields()

    # then
    assert [field.label for field in fields] == ['Name', 'Phone', 'I agree to the privacy notice', 'Resume']


def test_teamtailor_form_has_no_phone_country_search_field(opener, form_server):
    """Checks that the country search of the phone picker is not read as a text field."""
    # when
    with opener.open_form(url=form_server.url('teamtailor_apply.html')) as session:
        fields = session.read_fields()

    # then
    assert 'Search' not in [field.label for field in fields]


def test_cv_that_uploads_in_the_background_is_filled_once_the_upload_ends(opener, form_server, tmp_path):
    """Checks that the fill waits for a background upload, so the form is never sent while it runs."""
    # given
    cv_path = tmp_path / 'cv.pdf'
    cv_path.write_bytes(b'%PDF fake')
    plan = form_mapper.FormPlan(
        actions=[form_mapper.FormAction(field_id='f1', action=form_mapper.FieldAction.UPLOAD_CV), _fill('f0', 'Jane')],
        unanswerable_required=[],
    )

    # when
    with opener.open_form(url=form_server.url('background_upload.html#1500')) as session:
        session.read_fields()
        session.fill(plan=plan, cv_path=cv_path, cover_letter_path=None)
        status = session._page.locator('#cv-status').inner_text()
        missing = session.missing_required()

    # then
    assert (status, missing) == ('cv.pdf', [])


def test_cv_upload_that_does_not_end_leaves_the_cv_field_missing(opener, form_server, tmp_path, monkeypatch):
    """Checks that an upload still running at the time limit counts as not filled, so the form is not sent."""
    # given
    monkeypatch.setattr(settings, 'FORM_UPLOAD_TIMEOUT_SECONDS', 1)
    cv_path = tmp_path / 'cv.pdf'
    cv_path.write_bytes(b'%PDF fake')
    plan = form_mapper.FormPlan(
        actions=[form_mapper.FormAction(field_id='f1', action=form_mapper.FieldAction.UPLOAD_CV)], unanswerable_required=[]
    )

    # when
    with opener.open_form(url=form_server.url('background_upload.html#never')) as session:
        session.read_fields()
        session.fill(plan=plan, cv_path=cv_path, cover_letter_path=None)
        missing = session.missing_required()

    # then
    assert missing == ['Resume']


def test_factorial_form_is_read_with_its_fields_two_uploads_and_required_marks_and_no_cookie_checkbox(
    opener, form_server
):
    """Checks the generic reader on a saved Factorial page: fields, uploads, required marks, and no cookie settings."""
    # when
    with opener.open_form(url=form_server.url('factorial_apply.html')) as session:
        fields = session.read_fields()

    # then
    kind = form_reader.FieldKind
    labels = {field.label: field for field in fields}
    assert [(labels[label].kind, labels[label].required) for label in ('First name *', 'Last name *', 'Email *')] == [
        (kind.TEXT, True)
    ] * 3
    assert labels['Phone prefix'].options[:2] == ['Spain (+34)', 'United Kingdom (+44)']
    assert labels['Curriculum vitae'].kind == kind.FILE
    assert labels['How did you learn about this opportunity? *'].kind == kind.RADIO
    assert [field.kind for field in fields].count(kind.FILE) == 2
    assert 'Statistics' not in labels


def test_factorial_form_is_filled_and_the_values_and_the_cv_are_posted(opener, form_server, tmp_path):
    """Checks that the fill types into the planned fields, picks the options, uploads the CV and the form posts them."""
    # given
    cv_path = tmp_path / 'cv.pdf'
    cv_path.write_bytes(b'%PDF fake')
    action = form_mapper.FieldAction
    plan = form_mapper.FormPlan(
        actions=[
            _fill('f0', 'Jane'),
            _fill('f1', 'Doe'),
            form_mapper.FormAction(field_id='f2', action=action.SELECT, value='France (+33)'),
            _fill('f4', 'jane@example.com'),
            _fill('f6', 'Dear team'),
            form_mapper.FormAction(field_id='f7', action=action.UPLOAD_CV),
            _fill('f9', 'Immediately'),
            _fill('f10', '90000'),
            _fill('f11', 'Yes'),
            _fill('f12', 'A side project with embeddings'),
            _fill('f13', '8'),
            form_mapper.FormAction(field_id='f14', action=action.SELECT, value='Linkedin'),
            form_mapper.FormAction(field_id='f15', action=action.CHECK),
        ],
        unanswerable_required=[],
    )

    # when
    with opener.open_form(url=form_server.url('factorial_apply.html')) as session:
        session.read_fields()
        session.fill(plan=plan, cv_path=cv_path, cover_letter_path=None)
        outcome = session.submit()

    # then
    assert outcome == form_browser.SubmitOutcome.SENT
    [body] = form_server.posts
    for expected in (b'Jane', b'Doe', b'+33', b'jane@example.com', b'Dear team', b'filename="cv.pdf"', b'Linkedin'):
        assert expected in body


def test_file_widgets_with_an_empty_icon_label_are_named_by_their_own_question(opener, form_server):
    """Checks that a photo and a resume upload get different labels, so the CV is not planned into the photo."""
    # when
    with opener.open_form(url=form_server.url('file_widgets_with_icon_labels.html')) as session:
        fields = session.read_fields()

    # then
    kind = form_reader.FieldKind
    assert [(field.label, field.kind, field.required) for field in fields] == [
        ('Photo Choose file', kind.FILE, False),
        ('Resume Choose file', kind.FILE, True),
    ]


def test_manatal_form_is_read_with_its_fields_the_resume_upload_and_the_required_marks(opener, form_server):
    """Checks the generic reader on a saved Manatal page: the upload is named by the question before it, not "Choose file"."""
    # when
    with opener.open_form(url=form_server.url('manatal_apply.html')) as session:
        fields = session.read_fields()

    # then
    kind = form_reader.FieldKind
    assert [(field.label, field.kind, field.required) for field in fields[:5]] == [
        ('Full Name: *', kind.TEXT, True),
        ('Email: *', kind.TEXT, True),
        ('Phone: *', kind.TEXT, True),
        ('Cover Letter:', kind.TEXTAREA, False),
        ('Resume: *', kind.FILE, True),
    ]
    assert fields[5].kind == kind.CHECKBOX


def test_manatal_form_is_filled_with_the_values_the_cv_and_the_terms_checkbox(opener, form_server, tmp_path):
    """Checks that the fill writes the planned values, uploads the CV and ticks the terms box on a saved Manatal page."""
    # given
    cv_path = tmp_path / 'cv.pdf'
    cv_path.write_bytes(b'%PDF fake')
    plan = form_mapper.FormPlan(
        actions=[
            _fill('f0', 'Jane Doe'),
            _fill('f1', 'jane@example.com'),
            _fill('f2', '+4912345'),
            _fill('f3', 'Dear team'),
            form_mapper.FormAction(field_id='f4', action=form_mapper.FieldAction.UPLOAD_CV),
            form_mapper.FormAction(field_id='f5', action=form_mapper.FieldAction.CHECK),
        ],
        unanswerable_required=[],
    )

    # when
    with opener.open_form(url=form_server.url('manatal_apply.html')) as session:
        session.read_fields()
        session.fill(plan=plan, cv_path=cv_path, cover_letter_path=None)
        page = session._page
        values = [page.locator(f'#field{field_id}').input_value() for field_id in (1819182, 1819183, 1819184, 1819185)]
        uploaded = page.locator('input[type=file]').evaluate('element => element.files[0].name')
        is_terms_checked = page.locator('input[name=terms_and_condition]').is_checked()

    # then
    assert values == ['Jane Doe', 'jane@example.com', '+4912345', 'Dear team']
    assert uploaded == 'cv.pdf'
    assert is_terms_checked


def test_pinpoint_form_is_read_with_the_question_of_each_field_and_not_the_section_title(opener, form_server):
    """Checks that a section fieldset does not name the question: the sponsorship question keeps its own text."""
    # when
    with opener.open_form(url=form_server.url('pinpoint_apply.html')) as session:
        fields = session.read_fields()

    # then
    kind = form_reader.FieldKind
    labels = {field.label: field for field in fields}
    [sponsorship] = [field for field in fields if field.label.startswith('Will you now or in the future require')]
    assert (sponsorship.kind, sponsorship.options) == (kind.RADIO, ['Yes', 'No'])
    assert [(labels[label].kind, labels[label].required) for label in ('First Name', 'Last Name', 'Email Address')] == [
        (kind.TEXT, True)
    ] * 3
    assert [field.label for field in fields if field.kind == kind.FILE] == ['Attach Résumé / CV']
    assert labels['(Required) Allow us to process your personal information. *'].required
    assert 'Analytics and Performance cookies' not in labels


def test_pinpoint_form_is_filled_and_the_values_the_answer_and_the_cv_are_posted(opener, form_server, tmp_path):
    """Checks that the fill writes the planned values, picks the yes/no answer, uploads the CV and the form posts them."""
    # given
    cv_path = tmp_path / 'cv.pdf'
    cv_path.write_bytes(b'%PDF fake')
    action = form_mapper.FieldAction
    plan = form_mapper.FormPlan(
        actions=[
            _fill('f0', 'Jane'),
            _fill('f1', 'Doe'),
            _fill('f2', 'jane@example.com'),
            form_mapper.FormAction(field_id='f5', action=action.UPLOAD_CV),
            form_mapper.FormAction(field_id='f7', action=action.SELECT, value='No'),
            _fill('f8', 'An agent for ticket triage'),
            _fill('f9', 'A data migration'),
            form_mapper.FormAction(field_id='f13', action=action.CHECK),
        ],
        unanswerable_required=[],
    )

    # when
    with opener.open_form(url=form_server.url('pinpoint_apply.html')) as session:
        session.read_fields()
        session.fill(plan=plan, cv_path=cv_path, cover_letter_path=None)
        outcome = session.submit()

    # then
    assert outcome == form_browser.SubmitOutcome.SENT
    [body] = form_server.posts
    for expected in (b'Jane', b'jane@example.com', b'filename="cv.pdf"', b'An agent for ticket triage', b'false'):
        assert expected in body


def test_breezy_form_is_read_with_its_fields_the_resume_upload_and_required_marks_and_no_bot_trap(opener, form_server):
    """Checks the generic reader on a saved Breezy page: the hidden trap input for bots is not a field."""
    # when
    with opener.open_form(url=form_server.url('breezy_apply.html')) as session:
        fields = session.read_fields()

    # then
    kind = form_reader.FieldKind
    assert [(field.label, field.kind, field.required) for field in fields[1:]] == [
        ('Full Name', kind.TEXT, True),
        ('Email Address', kind.TEXT, True),
        ('Phone Number', kind.TEXT, True),
        ('cSummary', kind.TEXTAREA, False),
        ('Cover Letter', kind.TEXTAREA, False),
    ]
    assert (fields[0].kind, fields[0].required) == (kind.FILE, True)


def test_breezy_form_is_filled_with_the_values_and_the_cv_and_the_bot_trap_stays_empty(opener, form_server, tmp_path):
    """Checks that the fill writes the planned values and uploads the CV, and never writes into the hidden trap input."""
    # given
    cv_path = tmp_path / 'cv.pdf'
    cv_path.write_bytes(b'%PDF fake')
    plan = form_mapper.FormPlan(
        actions=[
            form_mapper.FormAction(field_id='f0', action=form_mapper.FieldAction.UPLOAD_CV),
            _fill('f1', 'Jane Doe'),
            _fill('f2', 'jane@example.com'),
            _fill('f3', '+4912345'),
            _fill('f5', 'Dear team'),
        ],
        unanswerable_required=[],
    )

    # when
    with opener.open_form(url=form_server.url('breezy_apply.html')) as session:
        session.read_fields()
        session.fill(plan=plan, cv_path=cv_path, cover_letter_path=None)
        page = session._page
        values = [page.locator(f'[name={name}]').input_value() for name in ('cName', 'cEmail', 'cPhoneNumber', 'cCoverLetter')]
        uploaded = page.locator('input[type=file]').evaluate('element => element.files[0].name')
        trap_value = page.locator('#hp_7f2b').input_value()

    # then
    assert values == ['Jane Doe', 'jane@example.com', '+4912345', 'Dear team']
    assert uploaded == 'cv.pdf'
    assert trap_value == ''


def test_uploaded_cv_gets_the_candidate_name_and_keeps_its_bytes(opener, form_server, tmp_path, monkeypatch):
    """Checks that the form receives CV_Jane_Doe.pdf while the file on disk is still cv.pdf."""
    # given
    monkeypatch.setattr(settings, 'CANDIDATE_NAME', 'Jane Doe')
    cv_path = tmp_path / 'cv.pdf'
    cv_path.write_bytes(b'%PDF fake')
    plan = form_mapper.FormPlan(
        actions=[
            _fill('f0', 'Jane'),
            _fill('f1', 'Doe'),
            _fill('f2', 'jane@example.com'),
            form_mapper.FormAction(field_id='f4', action=form_mapper.FieldAction.UPLOAD_CV),
            _fill('f5', 'Dear team'),
            form_mapper.FormAction(field_id='f6', action=form_mapper.FieldAction.SELECT, value='France'),
            form_mapper.FormAction(field_id='f7', action=form_mapper.FieldAction.SELECT, value='No'),
            form_mapper.FormAction(field_id='f8', action=form_mapper.FieldAction.CHECK),
        ],
        unanswerable_required=[],
    )

    # when
    with opener.open_form(url=form_server.url('greenhouse_like.html')) as session:
        session.read_fields()
        session.fill(plan=plan, cv_path=cv_path, cover_letter_path=None)
        session.submit()

    # then
    [body] = form_server.posts
    assert b'filename="CV_Jane_Doe.pdf"' in body
    assert b'%PDF fake' in body
