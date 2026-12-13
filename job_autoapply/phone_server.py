import html
import http.server
import json
import logging
import typing
import urllib.parse

import httpx

from . import autofill, models, phone_link, settings, store, submit_command, telegram

log = logging.getLogger(__name__)

LOCAL_HOST = '127.0.0.1'
TELEGRAM_TIMEOUT_SECONDS = 30
SENT_SEGMENT = 'sent'
SKIP_SEGMENT = 'skip'
# token, signature and the route name
ROUTE_SEGMENT_COUNT = 3

PAGE_TEMPLATE = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Apply</title>
<style>body{{font-family:sans-serif;margin:1rem}}</style>
</head><body>{body}</body></html>
"""


# The page itself removes a job, as it posts to its own server
SKIP_SCRIPT = """
document.querySelectorAll('[data-skip]').forEach((button) => {
  button.addEventListener('click', async () => {
    button.disabled = true;
    const response = await fetch(button.dataset.skip, {method: 'POST', cache: 'no-store'}).catch(() => null);
    if (response === null || !response.ok) {
      button.disabled = false;
      return;
    }
    button.closest('li').remove();
    document.getElementById('count').textContent = document.querySelectorAll('li').length;
  });
});
"""


def _open_all_item(form: autofill.WaitingForm) -> str:
    start = phone_link.start_link(signed_link=form.signed_link)
    skip = f'{form.signed_link}/{SKIP_SEGMENT}'
    return (
        f'<li {phone_link.START_LINK_ATTRIBUTE}="{html.escape(start)}">'
        f'<a href="{html.escape(form.job_url)}" target="_blank" rel="noopener">'
        f'{html.escape(form.company)} — {html.escape(form.title)}</a> '
        f'<button type="button" data-skip="{html.escape(skip)}" title="Remove">✕</button></li>'
    )


def open_all_body(forms: list[autofill.WaitingForm]) -> str:
    """Write the page body: the waiting jobs to review and a button for the extension to open the rest."""
    if not forms:
        return '<p>No forms wait for you.</p>'
    items = ''.join(_open_all_item(form=form) for form in forms)
    return (
        f'<p>Forms that wait for you: <span id="count">{len(forms)}</span>. '
        'Remove the jobs you do not want with ✕, then open the rest.</p>'
        f'<ol>{items}</ol>'
        f'<p><button type="button" id="{phone_link.OPEN_FORMS_BUTTON_ID}">Open the forms</button> '
        'The button needs the autofill extension.</p>'
        f'<script>{SKIP_SCRIPT}</script>'
    )


class AutofillService(typing.Protocol):
    def fill_payload(self, job_key: str) -> dict | None: ...

    def form_link(self, job_key: str) -> str | None: ...

    def record_sent(self, job_key: str) -> bool: ...

    def skip(self, job_key: str) -> bool: ...

    def waiting_forms(self) -> list[autofill.WaitingForm]: ...


def make_handler(autofill_service: AutofillService, prefix: str) -> type[http.server.BaseHTTPRequestHandler]:
    """Build the request handler of the server; `prefix` is the path in front of every route."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            path = urllib.parse.urlsplit(self.path).path
            segments = self._segments(path=path)
            if segments is None:
                self._send_not_found()
            elif segments[2] == phone_link.FILL_DATA_NAME:
                self._send_fill_data(segments=segments)
            elif segments[2] == phone_link.AUTOFILL_START_NAME:
                self._redirect_to_form(segments=segments)
            elif segments[2] == phone_link.OPEN_ALL_NAME:
                self._send_open_all(segments=segments)
            else:
                self._send_not_found()

        def do_POST(self) -> None:
            segments = self._segments(path=urllib.parse.urlsplit(self.path).path)
            if segments is not None and segments[2] == SENT_SEGMENT:
                self._record_sent(segments=segments)
                return
            if segments is not None and segments[2] == SKIP_SEGMENT:
                self._skip(segments=segments)
                return
            self._send_not_found()

        def _segments(self, path: str) -> list[str] | None:
            """Split a route address under the prefix into its parts; None for any other address."""
            if not path.startswith(f'{prefix}/'):
                return None
            segments = [urllib.parse.unquote(part) for part in path.removeprefix(prefix).split('/') if part]
            return segments if len(segments) == ROUTE_SEGMENT_COUNT else None

        def _send_fill_data(self, segments: list[str]) -> None:
            job_key = phone_link.job_key_from(token=segments[0], signature=segments[1])
            payload = autofill_service.fill_payload(job_key=job_key) if job_key is not None else None
            if payload is None:
                self._send_not_found()
                return
            self._send_bytes(status=200, content_type='application/json', body=json.dumps(payload).encode('utf-8'))

        def _send_open_all(self, segments: list[str]) -> None:
            if phone_link.job_key_from(token=segments[0], signature=segments[1]) != phone_link.OPEN_ALL_KEY:
                self._send_not_found()
                return
            self._send_page(status=200, body=open_all_body(forms=autofill_service.waiting_forms()))

        def _redirect_to_form(self, segments: list[str]) -> None:
            job_key = phone_link.job_key_from(token=segments[0], signature=segments[1])
            location = autofill_service.form_link(job_key=job_key) if job_key is not None else None
            if location is None:
                self._send_page(status=404, body="<p>This job is not waiting any more: it was sent or it is too old.</p>")
                return
            self._send_redirect(location=location)

        def _record_sent(self, segments: list[str]) -> None:
            job_key = phone_link.job_key_from(token=segments[0], signature=segments[1])
            if job_key is None or not autofill_service.record_sent(job_key=job_key):
                self._send_not_found()
                return
            self._send_bytes(status=200, content_type='application/json', body=json.dumps({'ok': True}).encode('utf-8'))

        def _skip(self, segments: list[str]) -> None:
            job_key = phone_link.job_key_from(token=segments[0], signature=segments[1])
            if job_key is None or not autofill_service.skip(job_key=job_key):
                self._send_not_found()
                return
            self._send_bytes(status=200, content_type='application/json', body=json.dumps({'ok': True}).encode('utf-8'))

        def _send_not_found(self) -> None:
            self._send_page(status=404, body='<p>Not found.</p>')

        def _send_page(self, status: int, body: str) -> None:
            text = PAGE_TEMPLATE.format(body=body)
            self._send_bytes(status=status, content_type='text/html; charset=utf-8', body=text.encode('utf-8'))

        def _send_redirect(self, location: str) -> None:
            self.send_response(http.HTTPStatus.SEE_OTHER)
            self.send_header('Location', location)
            self.send_header('Content-Length', '0')
            self.end_headers()

        def _send_bytes(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args) -> None:
            """Log nothing: the address holds the signature."""

    return Handler


def list_assist_jobs() -> list[models.Job]:
    """List the jobs for assisted apply; the store is opened per call, as it is bound to its thread."""
    job_store = store.JobStore(path=settings.DB_PATH)
    try:
        return submit_command.assist_jobs(job_store=job_store)
    finally:
        job_store.close()


def send_telegram_message(text: str) -> None:
    """Send a short message to the owner; it never raises."""
    with httpx.Client(timeout=TELEGRAM_TIMEOUT_SECONDS) as client:
        telegram.send_message(client=client, text=text)


def open_store() -> store.JobStore:
    return store.JobStore(path=settings.DB_PATH)


def url_prefix() -> str:
    """Return the path of the public address; the tunnel passes it on unchanged."""
    return urllib.parse.urlsplit(settings.PHONE_ASSIST_BASE_URL).path.rstrip('/')


def serve() -> None:
    """Run the phone server until it is stopped."""
    if not phone_link.is_enabled():
        raise SystemExit("PHONE_ASSIST_BASE_URL and PHONE_ASSIST_SECRET must be set")
    autofill_service = autofill.Autofill(
        open_store=open_store, waiting_jobs=list_assist_jobs, notify=send_telegram_message
    )
    handler = make_handler(autofill_service=autofill_service, prefix=url_prefix())
    with http.server.ThreadingHTTPServer((LOCAL_HOST, settings.PHONE_ASSIST_PORT), handler) as server:
        log.info("phone server started port=%s", settings.PHONE_ASSIST_PORT)
        server.serve_forever()
