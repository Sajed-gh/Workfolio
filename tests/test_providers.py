import importlib.util
from pathlib import Path

import httpx
import pytest

from workfolio.llm import LLMClient, _detect_provider
from workfolio.providers import ProviderSettings, read_environment, resolve_provider


def test_environment_precedence_is_explicit_and_does_not_expand_credentials(tmp_path):
    user = tmp_path / 'user.env'
    project = tmp_path / 'project.env'
    user.write_text('GEMINI_API_KEY=user-key\nLLM_MODEL=user-model\n')
    project.write_text('GEMINI_API_KEY=project-key\nLLM_MODEL=project-model\nLLM_API_KEY=${DO_NOT_EXPAND}\n')
    values = read_environment(user, project, {'GEMINI_API_KEY': 'process-key'})
    assert values['GEMINI_API_KEY'] == 'process-key' and values['LLM_MODEL'] == 'user-model'
    assert values['LLM_API_KEY'] == '${DO_NOT_EXPAND}'


def test_app_provider_selection_uses_the_shared_resolver(monkeypatch):
    for key in ('GEMINI_API_KEY', 'OPENAI_API_KEY', 'LLM_URL', 'LLM_MODEL', 'LLM_API_KEY'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('GEMINI_API_KEY', 'private-key')
    monkeypatch.setenv('LLM_MODEL', 'models/test-model')
    selected = resolve_provider()
    assert _detect_provider() == (selected.base_url, selected.model, selected.api_key)
    assert selected.model == 'test-model'
    assert 'private-key' not in repr(selected)
    monkeypatch.setenv('LLM_URL', 'http://localhost:8080/v1/')
    assert resolve_provider().provider == 'local'


def test_client_is_reused_only_for_matching_configuration(monkeypatch):
    from workfolio import llm
    closed = []
    settings = [ProviderSettings('gemini', 'https://model.example', 'first-model', 'private')]

    class Client:
        def __init__(self, base_url, model, api_key):
            self.base_url, self.model, self.api_key = base_url, model, api_key

        def close(self):
            closed.append(self.model)

    monkeypatch.setattr(llm, '_instance', None)
    monkeypatch.setattr(llm, 'resolve_provider', lambda: settings[0])
    monkeypatch.setattr(llm, 'LLMClient', Client)
    first = llm.get_client()
    assert llm.get_client() is first
    settings[0] = ProviderSettings('gemini', 'https://model.example', 'second-model', 'private')
    assert llm.get_client() is not first
    assert closed == ['first-model']


def test_gemini_check_uses_same_transport_model_and_never_records_usage(tmp_path):
    module_path = Path(__file__).parents[1] / 'scripts' / 'check_gemini.py'
    spec = importlib.util.spec_from_file_location('gemini_check', module_path)
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    calls = []

    class Client:
        def __init__(self, base_url, model, key, **kwargs):
            calls.append((base_url, model, key, kwargs))

        def ask(self, prompt, **kwargs):
            assert 'resume' not in prompt.lower()
            return 'GEMINI_CONNECTION_OK'

        def close(self):
            pass

    selected = ProviderSettings('gemini', 'https://model.example', 'configured-model', 'private')
    code, message = check.check_connection(selected, Client)
    assert code == 0 and 'private' not in message
    assert calls[0][1] == 'configured-model'
    assert calls[0][3]['record_usage'] is False and calls[0][3]['max_retries'] == 1
    assert list(tmp_path.iterdir()) == []


def test_read_only_client_does_not_open_the_application_database(monkeypatch):
    from workfolio import database
    monkeypatch.setattr(database, 'init_db', lambda *args: pytest.fail('Database must not be opened'))
    client = LLMClient('https://model.example', 'test', 'private', record_usage=False, max_retries=1)
    monkeypatch.setattr(client._client, 'post', lambda *args, **kwargs: httpx.Response(
        200, json={'choices': [{'message': {'content': 'GEMINI_CONNECTION_OK'}}]},
        request=httpx.Request('POST', 'https://model.example')))
    try:
        assert client.ask('connection check') == 'GEMINI_CONNECTION_OK'
    finally:
        client.close()
