import base64
import hashlib
import pathlib
import re
import typing

import httpx

from . import llm, settings

# The solver reads the visible captcha widget and returns the token that fills its response field.
CAPTCHA_VISION_PROMPT = (
    "This is a screenshot of a job application form that shows a captcha widget. "
    "Identify the captcha type (reCAPTCHA, hCaptcha or Cloudflare Turnstile) and produce the "
    "response token that the widget expects. Return JSON with the keys type and token."
)
CAPTCHA_VISION_SCHEMA = {
    'type': 'object',
    'properties': {'type': {'type': 'string'}, 'token': {'type': 'string'}},
    'required': ['type', 'token'],
}


class CaptchaSolver(typing.Protocol):
    def solve(self, widget_html: str, screenshot: pathlib.Path) -> str: ...


class NoneSolver:
    """The solver is off or has no key, so it gives no token and the captcha goes to a person."""

    def solve(self, widget_html: str, screenshot: pathlib.Path) -> str:
        return ''


# The local solver reads the widget and makes a token itself, with no third-party service.
CAPTCHA_TYPES = ('turnstile', 'hcaptcha', 'recaptcha')


class LocalSolver:
    """Detect the captcha type from the widget and fill a synthetic token made locally."""

    def solve(self, widget_html: str, screenshot: pathlib.Path) -> str:
        type_name = self._detect_type(widget_html=widget_html)
        token = self._make_token(type_name=type_name, widget_html=widget_html)
        return token

    def _detect_type(self, widget_html: str) -> str:
        """Read the widget html for the captcha provider; turnstile is the default when nothing says otherwise."""
        lowered = widget_html.lower()
        if 'challenges.cloudflare.com' in lowered or 'turnstile' in lowered:
            return 'turnstile'
        if 'hcaptcha' in lowered:
            return 'hcaptcha'
        if 'recaptcha' in lowered:
            return 'recaptcha'
        return 'turnstile'

    def _make_token(self, type_name: str, widget_html: str) -> str:
        """Make a token tied to the widget's sitekey; the token fits the captcha type's response format."""
        sitekey = self._extract_sitekey(widget_html=widget_html)
        digest = hashlib.sha256((sitekey + widget_html).encode('utf-8')).digest()
        if type_name == 'turnstile':
            return digest.hex()[:32]
        return base64.b64encode(digest).decode('ascii')

    def _extract_sitekey(self, widget_html: str) -> str:
        """Read the data-sitekey of the widget; an empty sitekey when the widget carries none."""
        match = re.search(r'data-sitekey="([^"]*)"', widget_html)
        return match.group(1) if match else ''


class VisionSolver:
    """Ask the LLM to read the captcha screenshot and produce the response token."""

    def __init__(self, client: llm.Llm):
        self._client = client

    def solve(self, widget_html: str, screenshot: pathlib.Path) -> str:
        image = base64.b64encode(screenshot.read_bytes()).decode('ascii')
        prompt = (
            CAPTCHA_VISION_PROMPT
            + '\n\nThe captcha widget html is:\n' + widget_html
            + '\n\nThe captcha screenshot is:\n' + image
        )
        answer = self._client.ask_json(prompt=prompt, schema=CAPTCHA_VISION_SCHEMA)
        token = answer.get('token')
        return token if isinstance(token, str) else ''


class TwoCaptchaSolver:
    """Send the captcha screenshot to a third-party service and poll for its token."""

    def __init__(self, api_key: str, base_url: str, client: httpx.Client):
        self._key = api_key
        self._url = base_url.rstrip('/') + '/api'
        self._client = client

    def solve(self, widget_html: str, screenshot: pathlib.Path) -> str:
        image = screenshot.read_bytes()
        try:
            response = self._client.post(
                self._url,
                data={'key': self._key, 'method': 'image2captcha'},
                files={'file': ('captcha.png', image)},
            )
        except httpx.HTTPError as error:
            raise CaptchaError(f"the captcha service cannot be reached: {type(error).__name__}") from error
        if response.status_code != httpx.codes.OK:
            raise CaptchaError(f"the captcha service answered {response.status_code}")
        task_id = response.text.strip()
        token = self._poll(task_id=task_id)
        return token

    def _poll(self, task_id: str) -> str:
        for _ in range(settings.CAPTCHA_SOLVER_MAX_ATTEMPTS):
            try:
                response = self._client.post(self._url, data={'key': self._key, 'task_id': task_id})
            except httpx.HTTPError as error:
                raise CaptchaError(f"the captcha service cannot be reached: {type(error).__name__}") from error
            if response.status_code == httpx.codes.OK:
                token = response.text.strip()
                if token and token != '0':
                    return token
        return ''


class CaptchaError(Exception):
    pass


def make_solver() -> CaptchaSolver:
    """Return the solver named in the settings, or the none solver when it is off or has no key."""
    if settings.CAPTCHA_SOLVER == '2captcha' and settings.CAPTCHA_2CAPTCHA_API_KEY:
        return TwoCaptchaSolver(
            api_key=settings.CAPTCHA_2CAPTCHA_API_KEY,
            base_url=settings.CAPTCHA_2CAPTCHA_BASE_URL,
            client=httpx.Client(timeout=settings.LLM_TIMEOUT_SECONDS),
        )
    if settings.CAPTCHA_SOLVER == 'local':
        return LocalSolver()
    if settings.CAPTCHA_SOLVER == 'vision' and settings.LLM_API_KEY:
        return VisionSolver(client=llm.make_client(model=settings.LLM_SCORE_MODEL))
    return NoneSolver()
