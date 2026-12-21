import collections.abc
import contextlib
import enum
import logging
import pathlib
import re
import typing
import urllib.parse

from playwright import sync_api

from . import applications, ats_forms, browser, form_mapper, form_reader, settings

log = logging.getLogger(__name__)

PAGE_LOAD_TIMEOUT_MS = 60_000
JOB_CLOSED_STATUSES = frozenset({404, 410})
FORM_APPEARS_TIMEOUT_MS = 15_000
VISIBLE_FIELD_SELECTOR = 'input:not([type=hidden]):visible, textarea:visible, select:visible'
# Pages that render on the server replace their form nodes once the scripts load.
PAGE_SETTLES_TIMEOUT_MS = 15_000
TYPING_DELAY_MS = 80
CLICK_TIMEOUT_MS = 10_000
FIELD_TIMEOUT_MS = 5_000
OPTIONS_APPEAR_TIMEOUT_MS = 4_000
CONFIRMATION_TIMEOUT_MS = 30_000
# The whole text of a progress label, such as "Uploading…" or "Uploading 40%"; help text that only mentions uploading does not match
UPLOAD_IN_PROGRESS_PATTERN = re.compile(r'^\s*uploading\s*(\.\.\.|…)?\s*(\d+\s*%)?\s*$', re.IGNORECASE)
UPLOAD_ACTIONS = frozenset({form_mapper.FieldAction.UPLOAD_CV, form_mapper.FieldAction.UPLOAD_COVER_LETTER})
VIEWPORT = {'width': 1280, 'height': 1024}
# A long list that does not have the answer, such as a school list, offers "Other" or "Other (Not Listed)"
OTHER_OPTION_SEARCH = 'Other'
OTHER_OPTION_PATTERN = re.compile(r'^other\b', re.IGNORECASE)

SUCCESS_TEXT_PATTERN = (
    r'thank you|thanks for applying|application (has been )?(submitted|received|sent)'
    r'|(received|submitted) your application|successfully submitted'
)
SUCCESS_URL_PATTERN = r'confirmation|thank|submitted|success'
VALIDATION_TEXT_PATTERN = (
    r'needs? corrections|missing entry|is required|are required|required field|please (fill|complete|enter|select)'
    r'|can.t be blank|must be filled'
)
SUBMIT_BUTTON_NAME = re.compile(r'submit|apply|send my application', re.IGNORECASE)
COOKIE_BUTTON_ATTRIBUTE = 'data-autoapply-cookie'
CODE_INPUT_ATTRIBUTE = 'data-autoapply-code'
# Greenhouse shows the step in the language of the job board
CODE_STEP_TEXT_PATTERN = (
    r'verification code|security code|enter the \d+-character code'
    r'|code de vérification|code de sécurité'
    r'|código de verificación|código de seguridad|código de verificação|código de segurança'
    r'|verificatiecode|beveiligingscode'
    r'|bestätigungscode|verifizierungscode|sicherheitscode'
    r'|codice di verifica|codice di sicurezza'
)

# A challenge is a visible frame of a captcha provider or a visible widget container. Turnstile draws its frame in a
# closed shadow root, so the container is the only thing a script can see. An invisible widget has a hidden or empty one.
HAS_CAPTCHA_SCRIPT = """
() => {
  const isVisible = (element) => {
    const rect = element.getBoundingClientRect();
    const style = getComputedStyle(element);
    return rect.width > 1 && rect.height > 1 && style.visibility !== 'hidden' && style.display !== 'none';
  };
  const isBadge = (element) => element.closest('.grecaptcha-badge, [data-size="invisible"]') !== null;
  const hasVisibleFrame = [...document.querySelectorAll('iframe')].some(
    (frame) =>
      /recaptcha|hcaptcha|challenges\\.cloudflare\\.com|turnstile/i.test(frame.src || '') &&
      !isBadge(frame) &&
      isVisible(frame)
  );
  const containers = [
    ...document.querySelectorAll('.cf-turnstile, .h-captcha, .g-recaptcha, div[data-sitekey], span[data-sitekey]'),
    ...[...document.querySelectorAll('input[name="cf-turnstile-response"]')].map((input) => input.parentElement),
  ];
  return (
    hasVisibleFrame || containers.some((container) => container !== null && !isBadge(container) && isVisible(container))
  );
}
"""

# A person solves the captcha before the click in assisted mode; the widget then fills its response field
# or goes away.
CAPTCHA_SOLVED_SCRIPT = (
    """
() => {
  const hasCaptcha = """
    + HAS_CAPTCHA_SCRIPT
    + """;
  const responseFields = document.querySelectorAll(
    'textarea[name=g-recaptcha-response], textarea[name=h-captcha-response], input[name=cf-turnstile-response]'
  );
  return [...responseFields].some((field) => field.value !== '') || !hasCaptcha();
}
"""
)

# The inputs of the e-mail code step: a row of one-character boxes, or else the inputs named after a code.
CODE_INPUTS_FUNCTION = """
() => {
  const isVisible = (element) => {
    const rect = element.getBoundingClientRect();
    const style = getComputedStyle(element);
    return rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden' && style.display !== 'none';
  };
  const skippedTypes = ['hidden', 'file', 'checkbox', 'radio', 'submit', 'button'];
  const inputs = [...document.querySelectorAll('input')].filter(
    (input) => isVisible(input) && !skippedTypes.includes(input.type)
  );
  const singleCharacterInputs = inputs.filter((input) => input.maxLength === 1);
  if (singleCharacterInputs.length >= 4) return singleCharacterInputs;
  return inputs.filter((input) => /code/i.test([input.getAttribute('aria-label'), input.name, input.id, input.placeholder].join(' ')));
}
"""

TAG_CODE_INPUTS_SCRIPT = (
    """
(attribute) => {
  const inputs = ("""
    + CODE_INPUTS_FUNCTION
    + """)();
  inputs.forEach((input) => input.setAttribute(attribute, ''));
  return inputs.length;
}
"""
)

PAGE_STATE_SCRIPT = (
    """
(patterns) => ({
  confirmationText: new RegExp(patterns.confirmation, 'i').test(document.body.innerText),
  validationText: new RegExp(patterns.validation, 'i').test(document.body.innerText),
  invalidCount: document.querySelectorAll('[aria-invalid="true"]').length,
  codeStep: new RegExp(patterns.codeStep, 'i').test(document.body.innerText) && ("""
    + CODE_INPUTS_FUNCTION
    + """)().length > 0,
})
"""
)

WAIT_FOR_RESULT_SCRIPT = (
    """
(arg) => {
  const hasCaptcha = """
    + HAS_CAPTCHA_SCRIPT
    + """;
  const codeInputs = """
    + CODE_INPUTS_FUNCTION
    + """;
  const text = document.body.innerText;
  const textFound = new RegExp(arg.patterns.confirmation, 'i').test(text);
  const urlFound = location.href !== arg.startUrl && new RegExp(arg.urlPattern, 'i').test(location.href);
  if ((textFound && !arg.before.confirmationText) || urlFound) return 'sent';
  // A person solves the captcha in assisted mode, so it is no result there
  if (!arg.assisted && hasCaptcha()) return 'captcha';
  const codeStepFound = new RegExp(arg.patterns.codeStep, 'i').test(text) && codeInputs().length > 0;
  // A person types the e-mail code in assisted mode
  if (!arg.assisted && codeStepFound && !arg.before.codeStep) return 'code_needed';
  const validationFound = new RegExp(arg.patterns.validation, 'i').test(text);
  const invalidCount = document.querySelectorAll('[aria-invalid="true"]').length;
  return (validationFound && !arg.before.validationText) || invalidCount > arg.before.invalidCount ? 'invalid' : false;
}
"""
)

# Deny or close the cookie notice; the button is tagged so the caller can click it. Never an accept button.
FIND_COOKIE_BUTTON_SCRIPT = (
    """
(attribute) => {
  const isVisible = (element) => {
    const rect = element.getBoundingClientRect();
    const style = getComputedStyle(element);
    return rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden' && style.display !== 'none';
  };
  const denyName = /^(deny|reject|decline|refuse)( all)?$|^(only|use) (necessary|essential|required)|^(necessary|essential|required)( cookies)? only$|^(reject|decline) (all|non-essential|optional)/i;
  const noticeName = /cookie|privacy|consent|tracking/i;
  const noticeOf = (element) => {
    let node = element.parentElement;
    for (let depth = 0; node && depth < 6; depth += 1, node = node.parentElement) {
      const text = node.innerText || '';
      if (text.length < 1500 && noticeName.test(text)) return node;
    }
    return null;
  };
  const clean = (text) => (text || '').replace(/\\s+/g, ' ').trim();
  const buttons = [...document.querySelectorAll('button, [role=button], a, input[type=button]')].filter(isVisible);
  const deny = buttons.find((button) => denyName.test(clean(button.innerText || button.value)) && noticeOf(button) !== null);
  if (deny) {
    deny.setAttribute(attribute, '');
    return true;
  }
  const closeName = /close|dismiss/i;
  const close = buttons.find((button) => {
    const name = clean(button.getAttribute('aria-label') || button.innerText || button.title);
    return (closeName.test(name) || name === '\\u00d7' || name === 'x') && noticeOf(button) !== null;
  });
  if (close) {
    close.setAttribute(attribute, '');
    return true;
  }
  return false;
}
"""
)


class FormError(Exception):
    pass


class SubmitNotClickedError(FormError):
    """The submit button could not be clicked, so nothing was sent."""


class UnfillableFieldError(Exception):
    """A field could not be filled; the field stays empty and the form goes on."""


class JobClosedError(Exception):
    """The ATS says the job is gone: an HTTP 404 or 410, or its "job not found" page."""


class NotAnAtsFormError(Exception):
    """The page after the redirects is not the form of a supported ATS."""


class SubmitOutcome(enum.StrEnum):
    SENT = 'sent'
    CAPTCHA = 'captcha'
    INVALID = 'invalid'
    CODE_NEEDED = 'code_needed'
    NO_CONFIRMATION = 'no_confirmation'


class FormSession(typing.Protocol):
    def read_fields(self) -> list[form_reader.FormField]: ...

    def dismiss_cookie_banner(self) -> None: ...

    def fill(self, plan: form_mapper.FormPlan, cv_path: pathlib.Path, cover_letter_path: pathlib.Path | None) -> None: ...

    def missing_required(self) -> list[str]: ...

    def has_captcha(self) -> bool: ...

    def screenshot(self, path: pathlib.Path) -> None: ...

    def enter_code(self, code: str) -> None: ...

    def submit(self, assisted: bool = False) -> SubmitOutcome: ...


class FormOpener(typing.Protocol):
    def open_form(self, url: str) -> contextlib.AbstractContextManager[FormSession]: ...


@contextlib.contextmanager
def _form_errors(action: str) -> collections.abc.Iterator[None]:
    try:
        yield
    except sync_api.Error as error:
        raise FormError(f"{action}: {type(error).__name__}") from error


class PlaywrightFormSession:
    def __init__(self, page: sync_api.Page) -> None:
        self._page = page
        self._fields: dict[str, form_reader.FormField] = {}
        self._filled_field_ids: set[str] = set()

    def read_fields(self) -> list[form_reader.FormField]:
        with _form_errors(action='cannot read the form'):
            fields = form_reader.read_form(page=self._page)
        self._fields = {field.field_id: field for field in fields}
        self._filled_field_ids = set()
        return fields

    def dismiss_cookie_banner(self) -> None:
        """Click Deny or Close on a cookie notice; never Accept. A notice that cannot be closed is left."""
        try:
            if self._page.evaluate(FIND_COOKIE_BUTTON_SCRIPT, COOKIE_BUTTON_ATTRIBUTE):
                self._page.locator(f'[{COOKIE_BUTTON_ATTRIBUTE}]').first.click(timeout=FIELD_TIMEOUT_MS)
        except sync_api.Error as error:
            log.warning("cannot close the cookie notice error=%s", type(error).__name__)

    def fill(self, plan: form_mapper.FormPlan, cv_path: pathlib.Path, cover_letter_path: pathlib.Path | None) -> None:
        """Fill the planned fields; a field that cannot be filled stays empty and is reported by `missing_required`."""
        for action in plan.actions:
            try:
                self._fill_field(action=action, cv_path=cv_path, cover_letter_path=cover_letter_path)
            except (sync_api.Error, UnfillableFieldError) as error:
                log.warning("cannot fill a field field_id=%s error=%s", action.field_id, type(error).__name__)
            else:
                self._filled_field_ids.add(action.field_id)
        if not self._uploads_ended():
            log.warning("a file upload did not end in time")
            self._filled_field_ids -= {action.field_id for action in plan.actions if action.action in UPLOAD_ACTIONS}

    def _uploads_ended(self) -> bool:
        """Wait while the page shows that a file is still uploading in the background."""
        try:
            self._page.get_by_text(UPLOAD_IN_PROGRESS_PATTERN).first.wait_for(
                state='hidden', timeout=settings.FORM_UPLOAD_TIMEOUT_SECONDS * 1000
            )
        except sync_api.TimeoutError:
            return False
        return True

    def missing_required(self) -> list[str]:
        """Return the labels of the required fields that the form fill did not fill."""
        return [
            field.label or field.field_id
            for field in self._fields.values()
            if field.required and field.field_id not in self._filled_field_ids
        ]

    def has_captcha(self) -> bool:
        with _form_errors(action='cannot look for a captcha'):
            return self._page.evaluate(HAS_CAPTCHA_SCRIPT)

    def screenshot(self, path: pathlib.Path) -> None:
        with _form_errors(action='cannot take a screenshot'):
            self._page.screenshot(path=str(path), full_page=True)

    def enter_code(self, code: str) -> None:
        """Type the e-mail code into the code inputs: one character each, or all of it into a single input."""
        with _form_errors(action='cannot enter the e-mail code'):
            count = self._page.evaluate(TAG_CODE_INPUTS_SCRIPT, CODE_INPUT_ATTRIBUTE)
            inputs = self._page.locator(f'[{CODE_INPUT_ATTRIBUTE}]')
            if count == 1:
                inputs.first.fill(code)
                return
            for index, character in enumerate(code[:count]):
                inputs.nth(index).press_sequentially(character)

    def submit(self, assisted: bool = False) -> SubmitOutcome:
        """Click the submit button and wait for a confirmation, a captcha, the e-mail code step or a validation message.

        Assisted: a person solves the captcha in the window, so a captcha is no result and the wait is long.
        """
        start_url = self._page.url
        patterns = {
            'confirmation': SUCCESS_TEXT_PATTERN,
            'validation': VALIDATION_TEXT_PATTERN,
            'codeStep': CODE_STEP_TEXT_PATTERN,
        }
        wait_timeout_ms = settings.ASSIST_WAIT_SECONDS * 1000 if assisted else CONFIRMATION_TIMEOUT_MS
        if assisted and not self._captcha_solved(timeout_ms=wait_timeout_ms):
            return SubmitOutcome.NO_CONFIRMATION
        try:
            state_before = self._page.evaluate(PAGE_STATE_SCRIPT, patterns)
            button = self._submit_button()
            # The middle of the screen is clear of a notice that sticks to the bottom
            button.evaluate("(element) => element.scrollIntoView({block: 'center'})")
            button.click(timeout=CLICK_TIMEOUT_MS)
        except sync_api.Error as error:
            # Playwright clicks only after its checks pass, so a failed click sent nothing
            raise SubmitNotClickedError(f"cannot click submit: {type(error).__name__}") from error
        arg = {
            'patterns': patterns,
            'urlPattern': SUCCESS_URL_PATTERN,
            'startUrl': start_url,
            'before': state_before,
            'assisted': assisted,
        }
        try:
            result = self._page.wait_for_function(WAIT_FOR_RESULT_SCRIPT, arg=arg, timeout=wait_timeout_ms)
        except sync_api.TimeoutError:
            return SubmitOutcome.NO_CONFIRMATION
        except sync_api.Error as error:
            raise FormError(f"cannot wait for the result: {type(error).__name__}") from error
        return SubmitOutcome(result.json_value())

    def _captcha_solved(self, timeout_ms: float) -> bool:
        """Wait for the person to solve a captcha that is visible before the click; False when the time ran out."""
        with _form_errors(action='cannot look for a captcha'):
            if not self._page.evaluate(HAS_CAPTCHA_SCRIPT):
                return True
            try:
                self._page.wait_for_function(CAPTCHA_SOLVED_SCRIPT, timeout=timeout_ms)
            except sync_api.TimeoutError:
                return False
        return True

    def _submit_button(self) -> sync_api.Locator:
        """Pick the visible submit button; some forms keep a hidden one for their captcha."""
        typed_buttons = self._page.locator('button[type=submit]:visible, input[type=submit]:visible')
        if typed_buttons.count() > 0:
            return typed_buttons.first
        return self._page.get_by_role('button', name=SUBMIT_BUTTON_NAME).first

    @staticmethod
    def _upload_payload(path: pathlib.Path) -> sync_api.FilePayload:
        """Give the file with the name that employers see, which can differ from the name on disk."""
        return {'name': applications.upload_name(file_name=path.name), 'mimeType': 'application/pdf', 'buffer': path.read_bytes()}

    def _select(self, locator: sync_api.Locator, value: str) -> None:
        """Pick an option of a native select, or open the menu of a combobox and click the option with the exact text."""
        if locator.get_attribute('role') != 'combobox':
            locator.select_option(label=value)
            return
        locator.click(timeout=FIELD_TIMEOUT_MS)
        self._page.get_by_role('option', name=value, exact=True).first.click(timeout=FIELD_TIMEOUT_MS)

    def _select_by_search(self, locator: sync_api.Locator, value: str) -> None:
        """Click the answer among the first options or find it by search; a list without it gets its "Other" option."""
        answer_pattern = re.compile(rf'^{re.escape(" ".join(value.split()))}$', re.IGNORECASE)
        searches = [('', answer_pattern), (value, answer_pattern), (OTHER_OPTION_SEARCH, OTHER_OPTION_PATTERN)]
        for search, pattern in searches:
            if self._click_searched_option(locator=locator, search=search, pattern=pattern):
                return
        raise UnfillableFieldError

    def _click_searched_option(self, locator: sync_api.Locator, search: str, pattern: re.Pattern) -> bool:
        """Type the search text (none: keep the first options) and click the first option that fits the pattern.

        False when no such option shows up."""
        locator.click(timeout=FIELD_TIMEOUT_MS)
        locator.press('ControlOrMeta+a')
        locator.press('Backspace')
        locator.press_sequentially(search, delay=TYPING_DELAY_MS)
        options = self._combobox_options(locator=locator)
        try:
            # The list shows its old options until the search result comes
            sync_api.expect(options.first).to_contain_text(search, ignore_case=True, timeout=OPTIONS_APPEAR_TIMEOUT_MS)
        except AssertionError:
            return False
        texts = [' '.join(text.split()) for text in options.all_inner_texts()]
        matches = [index for index, text in enumerate(texts) if pattern.search(text)]
        if not matches:
            return False
        options.nth(matches[0]).click(timeout=FIELD_TIMEOUT_MS)
        return True

    def _type_into_combobox(self, locator: sync_api.Locator, value: str) -> None:
        """Type the city, wait for the options and click the best one; no such option means no answer.

        Search boxes match a city name, not "city, country", and react to key presses, not to a set value.
        """
        city, _, country = (part.strip().lower() for part in value.partition(','))
        locator.click(timeout=FIELD_TIMEOUT_MS)
        locator.press_sequentially(city, delay=TYPING_DELAY_MS)
        options = self._combobox_options(locator=locator)
        options.first.wait_for(timeout=OPTIONS_APPEAR_TIMEOUT_MS)
        texts = [text.lower() for text in options.all_inner_texts()]
        with_city = [index for index, text in enumerate(texts) if city in text]
        with_country = [index for index in with_city if country and country in texts[index]]
        best = with_country or with_city
        if not best:
            raise UnfillableFieldError
        options.nth(best[0]).click(timeout=FIELD_TIMEOUT_MS)

    def _combobox_options(self, locator: sync_api.Locator) -> sync_api.Locator:
        """Give the options of this combobox's own list, so another open menu on the page is not used."""
        list_id = locator.get_attribute('aria-controls')
        if list_id:
            return self._page.locator(f'[id="{list_id}"] [role=option]')
        return self._page.locator(form_reader.MENU_OPTION_SELECTOR)

    def _click_button_option(self, option_id: str) -> None:
        """Click one button of a button group and check that the page marks it as selected."""
        button = self._page.locator(form_reader.locator_selector(field_id=option_id))
        button.click(timeout=FIELD_TIMEOUT_MS)
        try:
            sync_api.expect(button).to_have_attribute('aria-pressed', 'true', timeout=FIELD_TIMEOUT_MS)
        except AssertionError as error:
            raise UnfillableFieldError from error

    def _fill_field(
        self, action: form_mapper.FormAction, cv_path: pathlib.Path, cover_letter_path: pathlib.Path | None
    ) -> None:
        field = self._fields[action.field_id]
        locator = self._page.locator(form_reader.locator_selector(field_id=field.field_id))
        if action.action == form_mapper.FieldAction.FILL:
            if locator.get_attribute('role') == 'combobox':
                self._type_into_combobox(locator=locator, value=action.value)
            else:
                locator.fill(action.value)
        elif action.action == form_mapper.FieldAction.SELECT and field.searchable:
            self._select_by_search(locator=locator, value=action.value)
        elif action.action == form_mapper.FieldAction.SELECT and field.kind == form_reader.FieldKind.SELECT:
            self._select(locator=locator, value=action.value)
        elif action.action == form_mapper.FieldAction.SELECT and field.kind == form_reader.FieldKind.BUTTON_GROUP:
            self._click_button_option(option_id=f'{field.field_id}-{field.options.index(action.value)}')
        elif action.action == form_mapper.FieldAction.SELECT:
            option_id = f'{field.field_id}-{field.options.index(action.value)}'
            self._page.locator(form_reader.locator_selector(field_id=option_id)).check(force=True)
        elif action.action == form_mapper.FieldAction.CHECK:
            locator.check(force=True)
        elif action.action == form_mapper.FieldAction.CHECK_OPTIONS:
            for option in action.value.split(form_mapper.OPTION_SEPARATOR):
                option_id = f'{field.field_id}-{field.options.index(option)}'
                self._page.locator(form_reader.locator_selector(field_id=option_id)).check(force=True)
        elif action.action == form_mapper.FieldAction.UPLOAD_CV:
            locator.set_input_files(self._upload_payload(path=cv_path))
        elif action.action == form_mapper.FieldAction.UPLOAD_COVER_LETTER and cover_letter_path is not None:
            locator.set_input_files(self._upload_payload(path=cover_letter_path))
        else:
            raise UnfillableFieldError


class ChromiumFormOpener:
    """Open forms one page at a time in the shared browser."""

    def __init__(
        self,
        browser: browser.LazyBrowser,
        is_form_host: collections.abc.Callable[[str | None], bool] = ats_forms.is_form_host,
        viewport: dict[str, int] | None = VIEWPORT,
    ) -> None:
        self._browser = browser
        self._is_form_host = is_form_host
        self._viewport = viewport

    def _page_options(self) -> dict[str, typing.Any]:
        # viewport=None means "not set" to Playwright and gives the default size; no_viewport takes the window size
        return {'viewport': self._viewport} if self._viewport is not None else {'no_viewport': True}

    @contextlib.contextmanager
    def open_form(self, url: str) -> collections.abc.Iterator[PlaywrightFormSession]:
        with _form_errors(action='cannot open the form'):
            page = self._browser.launch().new_page(**self._page_options())
            page.set_default_timeout(FIELD_TIMEOUT_MS)
        try:
            with _form_errors(action='cannot open the form'):
                response = page.goto(url, wait_until='domcontentloaded', timeout=PAGE_LOAD_TIMEOUT_MS)
                is_gone = response is not None and response.status in JOB_CLOSED_STATUSES
                if is_gone or ats_forms.is_job_not_found_page(page_url=page.url):
                    raise JobClosedError
                # Wait for a visible field: hidden inputs and cookie checkboxes can come first in the page
                page.wait_for_selector(VISIBLE_FIELD_SELECTOR, timeout=FORM_APPEARS_TIMEOUT_MS)
            with contextlib.suppress(sync_api.TimeoutError):
                page.wait_for_load_state('networkidle', timeout=PAGE_SETTLES_TIMEOUT_MS)
            with _form_errors(action='cannot check the page'):
                has_file_input = page.locator('input[type=file]').count() > 0
            page_hostname = urllib.parse.urlsplit(page.url).hostname
            is_form_page = self._is_form_host(page_hostname) or ats_forms.is_own_site_form(
                requested_url=url, page_hostname=page_hostname
            )
            if not is_form_page or not has_file_input:
                raise NotAnAtsFormError
            yield PlaywrightFormSession(page=page)
        finally:
            with contextlib.suppress(sync_api.Error):
                page.close()
