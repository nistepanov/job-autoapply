import http.server
import threading

import pytest
from playwright import sync_api

from job_autoapply import autofill, extension_build, phone_link, phone_server, settings

pytestmark = pytest.mark.chromium

PREFIX = '/apply'
GLOBEX_KEY = 'ashby:globex-1'
INITECH_KEY = 'ashby:initech-2'
# Keeps the messages in the page, so the test reads them with no wait
CHROME_STUB = """
window.sentMessages = [];
window.chrome = {runtime: {sendMessage: (message) => { window.sentMessages.push(message); }}};
"""
CROSS_BUTTONS = 'button[data-skip]'


class FakeAutofill:
    """List two waiting jobs and remember the ones the person removed; it refuses every removal when told so."""

    def __init__(self) -> None:
        self.skipped: list[str] = []
        self.is_skip_refused = False

    def waiting_forms(self) -> list[autofill.WaitingForm]:
        return [
            autofill.WaitingForm(
                company=job_key.split(':')[1],
                title='Engineer',
                job_url=f'https://jobs.ashbyhq.com/{job_key}',
                signed_link=phone_link.link_for(job_key=job_key),
            )
            for job_key in (GLOBEX_KEY, INITECH_KEY)
            if job_key not in self.skipped
        ]

    def skip(self, job_key: str) -> bool:
        if self.is_skip_refused:
            return False
        self.skipped.append(job_key)
        return True


@pytest.fixture
def autofill_service() -> FakeAutofill:
    return FakeAutofill()


@pytest.fixture
def list_page_url(monkeypatch, autofill_service):
    handler = phone_server.make_handler(autofill_service=autofill_service, prefix=PREFIX)
    httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setattr(settings, 'PHONE_ASSIST_BASE_URL', f'http://127.0.0.1:{httpd.server_port}{PREFIX}')
    monkeypatch.setattr(settings, 'PHONE_ASSIST_SECRET', 'top-secret')
    yield phone_link.open_all_link()
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def page():
    with sync_api.sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        yield chromium.new_page()
        chromium.close()


def _open_list_page(page: sync_api.Page, url: str) -> None:
    """Open the list the way the browser does with the extension: the page loads, then the extension script runs."""
    page.add_init_script(CHROME_STUB)
    page.goto(url)
    page.add_script_tag(content=extension_build.build_open_all_script())


def test_job_removed_with_the_cross_is_skipped_on_the_server_and_its_form_is_not_opened(page, list_page_url, autofill_service):
    """Checks the review step: the cross removes a job for good, and the button opens only the forms that are left."""
    # given
    _open_list_page(page, list_page_url)

    # when
    page.locator(CROSS_BUTTONS).first.click()
    page.wait_for_function("() => document.querySelectorAll('li').length === 1")
    page.get_by_role('button', name='Open the forms').click()

    # then
    assert autofill_service.skipped == [GLOBEX_KEY]
    assert page.inner_text('#count') == '1'
    assert page.evaluate('() => window.sentMessages') == [
        {'type': 'open-forms', 'urls': [phone_link.start_link(signed_link=phone_link.link_for(job_key=INITECH_KEY))]}
    ]


def test_job_stays_on_the_list_when_the_server_refuses_to_remove_it(page, list_page_url, autofill_service):
    """Checks that the page shows only what the server did: a refused removal keeps the job, and the cross works again."""
    # given
    autofill_service.is_skip_refused = True
    _open_list_page(page, list_page_url)

    # when
    page.locator(CROSS_BUTTONS).first.click()
    page.wait_for_function(f"() => !document.querySelector('{CROSS_BUTTONS}').disabled")

    # then
    assert page.locator('li').count() == 2
    assert autofill_service.skipped == []


def test_open_button_sends_the_forms_once_even_when_pressed_twice(page, list_page_url):
    """Checks that a double press does not open every form two times."""
    # given
    _open_list_page(page, list_page_url)

    # when
    page.get_by_role('button', name='Open the forms').dblclick()

    # then
    assert len(page.evaluate('() => window.sentMessages')) == 1
