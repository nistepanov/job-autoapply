import base64
import binascii
import hashlib
import hmac
import urllib.parse

from . import settings

SIGNATURE_LENGTH = 32
AUTOFILL_FRAGMENT_KEY = 'autoapply'
FILL_DATA_NAME = 'fill.json'
AUTOFILL_START_NAME = 'go'
START_LINK_ATTRIBUTE = 'data-autoapply-start'
OPEN_FORMS_BUTTON_ID = 'autoapply-open-forms'
OPEN_ALL_NAME = 'all'
# The list link is signed like a job link, with this fixed name in place of a job key
OPEN_ALL_KEY = 'open-all'


def _signature(job_key: str) -> str:
    digest = hmac.new(settings.PHONE_ASSIST_SECRET.encode('utf-8'), job_key.encode('utf-8'), hashlib.sha256)
    return digest.hexdigest()[:SIGNATURE_LENGTH]


def is_enabled() -> bool:
    """Tell whether the phone flow is set up: it needs both the public address and the secret."""
    return bool(settings.PHONE_ASSIST_BASE_URL) and bool(settings.PHONE_ASSIST_SECRET)


def link_for(job_key: str) -> str | None:
    """Return the signed address of a job on the phone server, or None when the flow is off."""
    if not is_enabled():
        return None
    token = base64.urlsafe_b64encode(job_key.encode('utf-8')).decode('ascii').rstrip('=')
    return f"{settings.PHONE_ASSIST_BASE_URL.rstrip('/')}/{token}/{_signature(job_key=job_key)}"


def job_key_from(token: str, signature: str) -> str | None:
    """Return the job key of a link, or None when the token or the signature is bad."""
    if not is_enabled():
        return None
    try:
        padded = token + '=' * (-len(token) % 4)
        job_key = base64.urlsafe_b64decode(padded.encode('ascii')).decode('utf-8')
    except (binascii.Error, UnicodeError):
        return None
    if not hmac.compare_digest(signature.encode('utf-8'), _signature(job_key=job_key).encode('utf-8')):
        return None
    return job_key


def autofill_link(apply_url: str, signed_link: str) -> str:
    """Return the apply link with the address of the fill data in its fragment; the browser never sends a fragment."""
    page_url = urllib.parse.urldefrag(apply_url).url
    return f'{page_url}#{AUTOFILL_FRAGMENT_KEY}={signed_link}/{FILL_DATA_NAME}'


def start_link(signed_link: str) -> str:
    """Return the address that sends the person on to the form of a job."""
    return f'{signed_link}/{AUTOFILL_START_NAME}'


def open_all_link() -> str | None:
    """Return the address of the page that lists all waiting forms, or None when the flow is off."""
    signed_link = link_for(job_key=OPEN_ALL_KEY)
    return f'{signed_link}/{OPEN_ALL_NAME}' if signed_link is not None else None
