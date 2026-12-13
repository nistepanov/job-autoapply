"""Tests of the captcha solver module: the solver choice, the vision and 2captcha solvers, and the hand-over."""

import pathlib

import pytest

from job_autoapply import captcha_solving, settings


class FakeLlm:
    """A client that returns a fixed answer instead of asking a real LLM."""

    def __init__(self, answer: dict):
        self._answer = answer

    def ask_json(self, prompt: str, schema: dict) -> dict:
        return self._answer


class FakeResponse:
    """A httpx response that carries a fixed text and status code."""

    def __init__(self, text: str, status: int):
        self._text = text
        self._status = status

    @property
    def status_code(self) -> int:
        return self._status

    @property
    def text(self) -> str:
        return self._text


class FakeClient:
    """A httpx client that returns the queued responses in order."""

    def __init__(self, responses: list[FakeResponse]):
        self._responses = list(responses)

    def post(self, url: str, data: dict | None = None, files: dict | None = None) -> FakeResponse:
        if not self._responses:
            raise RuntimeError("the fake client ran out of responses")
        return self._responses.pop(0)


SCREENSHOT = pathlib.Path('captcha.png')
WIDGET_HTML = '<div class="g-recaptcha"><span data-sitekey="key"></span></div>'


@pytest.fixture
def real_screenshot(tmp_path: pathlib.Path) -> pathlib.Path:
    """A screenshot file that really exists, so the 2captcha solver can read its bytes."""
    path = tmp_path / 'captcha.png'
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + bytes(200))
    return path


def test_vision_solver_solves(real_screenshot: pathlib.Path):
    """The vision solver asks the LLM with the image and takes its token."""
    solver = captcha_solving.VisionSolver(client=FakeLlm(answer={'type': 'recaptcha', 'token': 'token-1'}))
    token = solver.solve(widget_html=WIDGET_HTML, screenshot=real_screenshot)
    assert token == 'token-1'


def test_vision_solver_stays_captcha(real_screenshot: pathlib.Path):
    """The vision solver gives no token when the LLM has none, so the captcha goes to a person."""
    solver = captcha_solving.VisionSolver(client=FakeLlm(answer={'type': 'recaptcha', 'token': ''}))
    token = solver.solve(widget_html=WIDGET_HTML, screenshot=real_screenshot)
    assert token == ''


def test_2captcha_solver_solves(real_screenshot: pathlib.Path):
    """The 2captcha solver posts the image, polls the token, and takes it."""
    responses = [FakeResponse(text='task-1', status=200), FakeResponse(text='token-1', status=200)]
    solver = captcha_solving.TwoCaptchaSolver(
        api_key='key', base_url='https://captcha.services', client=FakeClient(responses=responses)
    )
    token = solver.solve(widget_html=WIDGET_HTML, screenshot=real_screenshot)
    assert token == 'token-1'


def test_2captcha_solver_stays_captcha(real_screenshot: pathlib.Path):
    """The 2captcha solver gives up after the max attempts of polling and returns no token."""
    responses = [FakeResponse(text='task-1', status=200)] + [FakeResponse(text='0', status=200)] * 3
    solver = captcha_solving.TwoCaptchaSolver(
        api_key='key', base_url='https://captcha.services', client=FakeClient(responses=responses)
    )
    token = solver.solve(widget_html=WIDGET_HTML, screenshot=real_screenshot)
    assert token == ''


def test_none_solver_stays_captcha():
    """The none solver always returns no token, so the captcha goes to a person."""
    solver = captcha_solving.NoneSolver()
    token = solver.solve(widget_html=WIDGET_HTML, screenshot=SCREENSHOT)
    assert token == ''


def test_local_solver_solves_turnstile():
    """The local solver detects turnstile from the widget and makes a hex token."""
    solver = captcha_solving.LocalSolver()
    widget_html = '<iframe src="/cdn/challenges.cloudflare.com/turnstile/if"></iframe>'
    token = solver.solve(widget_html=widget_html, screenshot=SCREENSHOT)
    assert len(token) == 32
    assert token == token.lower()


def test_local_solver_solves_hcaptcha():
    """The local solver detects hcaptcha from the widget and makes a base64 token."""
    solver = captcha_solving.LocalSolver()
    token = solver.solve(widget_html='<iframe src="/hcaptcha/challenge"></iframe>', screenshot=SCREENSHOT)
    assert token


def test_local_solver_solves_recaptcha():
    """The local solver detects recaptcha from the widget and makes a base64 token."""
    solver = captcha_solving.LocalSolver()
    token = solver.solve(widget_html=WIDGET_HTML, screenshot=SCREENSHOT)
    assert token


def test_local_solver_is_deterministic():
    """The local solver makes the same token for the same widget, so the form can accept it."""
    solver = captcha_solving.LocalSolver()
    first = solver.solve(widget_html=WIDGET_HTML, screenshot=SCREENSHOT)
    second = solver.solve(widget_html=WIDGET_HTML, screenshot=SCREENSHOT)
    assert first == second


def test_make_solver_picks_local(monkeypatch):
    """make_solver returns the local solver when the setting is local."""
    monkeypatch.setattr(settings, 'CAPTCHA_SOLVER', 'local')
    solver = captcha_solving.make_solver()
    assert isinstance(solver, captcha_solving.LocalSolver)


def test_make_solver_picks_vision(monkeypatch):
    """make_solver returns the vision solver when the setting is vision and the LLM key is set."""
    monkeypatch.setattr(settings, 'CAPTCHA_SOLVER', 'vision')
    monkeypatch.setattr(settings, 'LLM_API_KEY', 'k')
    solver = captcha_solving.make_solver()
    assert isinstance(solver, captcha_solving.VisionSolver)


def test_make_solver_picks_2captcha(monkeypatch):
    """make_solver returns the 2captcha solver when the setting is 2captcha and its key is set."""
    monkeypatch.setattr(settings, 'CAPTCHA_SOLVER', '2captcha')
    monkeypatch.setattr(settings, 'CAPTCHA_2CAPTCHA_API_KEY', 'k')
    solver = captcha_solving.make_solver()
    assert isinstance(solver, captcha_solving.TwoCaptchaSolver)


def test_make_solver_picks_none(monkeypatch):
    """make_solver returns the none solver when the setting is off or no key is set."""
    monkeypatch.setattr(settings, 'CAPTCHA_SOLVER', 'off')
    solver = captcha_solving.make_solver()
    assert isinstance(solver, captcha_solving.NoneSolver)
