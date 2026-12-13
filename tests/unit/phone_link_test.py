import pytest

from job_autoapply import phone_link, settings

JOB_KEY = 'ashby:globex:abc-123/é'


@pytest.fixture(autouse=True)
def phone_flow_is_on(monkeypatch):
    monkeypatch.setattr(settings, 'PHONE_ASSIST_BASE_URL', 'https://example.org/apply')
    monkeypatch.setattr(settings, 'PHONE_ASSIST_SECRET', 'top-secret')


def _parts(link: str) -> tuple[str, str]:
    token, signature = link.removeprefix('https://example.org/apply/').split('/')
    return token, signature


def test_link_holds_the_encoded_job_key_and_a_signature_that_gives_the_key_back():
    """Checks the round trip: the server finds the job from the link alone."""
    # when
    link = phone_link.link_for(job_key=JOB_KEY)
    token, signature = _parts(link=link)

    # then
    assert '=' not in token
    assert len(signature) == 32
    assert phone_link.job_key_from(token=token, signature=signature) == JOB_KEY


def test_changed_signature_or_token_gives_no_job_key():
    """Checks that a link made up by a stranger opens nothing."""
    # given
    token, signature = _parts(link=phone_link.link_for(job_key=JOB_KEY))
    other_token, _ = _parts(link=phone_link.link_for(job_key='other'))

    # then
    assert phone_link.job_key_from(token=token, signature='0' * 32) is None
    assert phone_link.job_key_from(token=other_token, signature=signature) is None
    assert phone_link.job_key_from(token=token, signature='') is None


@pytest.mark.parametrize('token', ['!!!', '', '/', '\xff'])
def test_bad_token_gives_no_job_key_and_no_error(token):
    """Checks that garbage in the address never raises."""
    # then
    assert phone_link.job_key_from(token=token, signature='0' * 32) is None


@pytest.mark.parametrize(('base_url', 'secret'), [('', 'top-secret'), ('https://example.org/apply', '')])
def test_flow_is_off_unless_both_the_address_and_the_secret_are_set(base_url, secret, monkeypatch):
    """Checks that no link is made, and none is accepted, with half of the setup."""
    # given
    token, signature = _parts(link=phone_link.link_for(job_key=JOB_KEY))
    monkeypatch.setattr(settings, 'PHONE_ASSIST_BASE_URL', base_url)
    monkeypatch.setattr(settings, 'PHONE_ASSIST_SECRET', secret)

    # then
    assert phone_link.link_for(job_key=JOB_KEY) is None
    assert phone_link.job_key_from(token=token, signature=signature) is None


def test_start_link_adds_the_start_route_to_a_signed_link():
    """Checks the address that the report gives for a job, so the report and the server agree on the route."""
    # when
    link = phone_link.start_link(signed_link=phone_link.link_for(job_key=JOB_KEY))

    # then
    assert link == f'{phone_link.link_for(job_key=JOB_KEY)}/go'


def test_open_all_link_is_signed_with_the_fixed_name_and_gives_it_back():
    """Checks that the list link is accepted by the server as the list link and not as a job link."""
    # when
    link = phone_link.open_all_link()
    token, signature, route = link.removeprefix('https://example.org/apply/').split('/')

    # then
    assert route == 'all'
    assert phone_link.job_key_from(token=token, signature=signature) == phone_link.OPEN_ALL_KEY


def test_open_all_link_is_none_when_the_flow_is_off(monkeypatch):
    """Checks that no list link is made without the address and the secret."""
    # given
    monkeypatch.setattr(settings, 'PHONE_ASSIST_SECRET', '')

    # then
    assert phone_link.open_all_link() is None
