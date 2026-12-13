import json

import pytest

from job_autoapply import __main__ as main_module
from job_autoapply import boards, extension_build, form_browser, form_mapper, form_reader, phone_link

BASE_URL = 'https://autofill.example.org/apply'
FORM_HOST_PATTERNS = [
    'https://jobs.ashbyhq.com/*',
    'https://jobs.lever.co/*',
    'https://jobs.eu.lever.co/*',
    'https://apply.workable.com/*',
]


def test_manifest_gives_the_form_hosts_and_the_server_host_and_runs_each_script_on_its_own_hosts_only():
    """Checks the permissions: the least that is needed, so the extension cannot read other sites."""
    # when
    manifest = extension_build.build_manifest(base_url=BASE_URL)

    # then
    assert manifest['manifest_version'] == 3
    assert manifest['name'] == 'Job autoapply autofill'
    assert manifest['host_permissions'] == [*FORM_HOST_PATTERNS, 'https://autofill.example.org/*']
    assert manifest['content_scripts'] == [
        {'matches': FORM_HOST_PATTERNS, 'js': ['content.js'], 'run_at': 'document_idle'},
        {'matches': ['https://autofill.example.org/*'], 'js': ['open_all.js'], 'run_at': 'document_idle'},
    ]
    assert manifest['background'] == {'service_worker': 'background.js'}


def test_form_hosts_of_the_extension_are_the_hosts_of_the_captcha_sources():
    """Checks that the host list follows the form hosts of the server, so a new host is added in one place."""
    assert set(extension_build.CAPTCHA_FORM_HOSTS) == {
        boards.ASHBY_HOST,
        boards.LEVER_HOST,
        boards.LEVER_EU_HOST,
        boards.WORKABLE_FORM_HOST,
    }


def test_content_script_holds_the_reader_the_success_patterns_and_the_action_kinds_of_the_server():
    """Checks that the page script is built from the server's own code, so the two cannot drift apart."""
    # when
    content_script = extension_build.build_content_script()

    # then
    assert form_reader.READ_FORM_SCRIPT in content_script
    assert json.dumps(form_browser.SUCCESS_TEXT_PATTERN) in content_script
    assert json.dumps(form_browser.SUCCESS_URL_PATTERN) in content_script
    assert json.dumps(form_reader.FIELD_ID_ATTRIBUTE) in content_script
    assert json.dumps({str(action): [str(kind) for kind in kinds] for action, kinds in form_mapper.ACTION_KINDS.items()}) in content_script
    assert '__' not in content_script.replace('__proto__', '')


def test_content_script_has_no_call_that_submits_the_form():
    """Checks the promise to the person: the script fills fields and leaves the submit to the person."""
    # when
    content_script = extension_build.build_content_script()

    # then
    assert '.submit(' not in content_script
    assert 'requestSubmit' not in content_script


def test_background_script_is_tied_to_the_host_of_the_base_address():
    """Checks that the background script fetches only from the configured server."""
    # when
    background_script = extension_build.build_background_script(base_url=BASE_URL)

    # then
    assert 'const ALLOWED_HOST = "autofill.example.org";' in background_script
    assert '__' not in background_script


def test_build_writes_the_manifest_and_the_three_scripts(tmp_path):
    """Checks the four files of the folder that the person loads in the browser."""
    # when
    extension_build.build_extension(out_dir=tmp_path / 'extension', base_url=BASE_URL)

    # then
    names = sorted(path.name for path in (tmp_path / 'extension').iterdir())
    assert names == ['background.js', 'content.js', 'manifest.json', 'open_all.js']
    assert json.loads((tmp_path / 'extension' / 'manifest.json').read_text())['host_permissions'][-1] == 'https://autofill.example.org/*'


def test_build_command_writes_the_extension_to_the_given_folder(tmp_path, capsys):
    """Checks the command line: the folder is the first argument and the address comes from the option."""
    # when
    main_module.main(['build-extension', str(tmp_path / 'out'), '--base-url', BASE_URL])

    # then
    assert (tmp_path / 'out' / 'content.js').is_file()
    assert 'Extension written to' in capsys.readouterr().out


def test_build_command_without_an_address_stops(tmp_path):
    """Checks that no extension is built when it would have no server to talk to."""
    # then
    with pytest.raises(SystemExit):
        main_module.main(['build-extension', str(tmp_path / 'out'), '--base-url', ''])
    assert not (tmp_path / 'out').exists()


def test_build_writes_the_open_all_script_with_the_link_attribute_filled(tmp_path):
    """Checks that the list script looks for the same attribute that the server puts on the links."""
    # when
    extension_build.build_extension(out_dir=tmp_path / 'extension', base_url=BASE_URL)

    # then
    open_all_script = (tmp_path / 'extension' / 'open_all.js').read_text()
    assert json.dumps(phone_link.START_LINK_ATTRIBUTE) in open_all_script
    assert '__' not in open_all_script
