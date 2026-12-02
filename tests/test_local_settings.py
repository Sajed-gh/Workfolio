import json
import os
import stat

import pytest

from workfolio.local_settings import KEY_FILE, SETTINGS_FILE, migrate_settings, read_settings, save_settings
from workfolio.providers import read_environment


def test_encrypted_round_trip_and_restart(tmp_path):
    secret = 'private-api-key-"$not-expanded'
    save_settings(tmp_path, {"GEMINI_API_KEY": secret, "LLM_MODEL": "model"})
    assert secret.encode() not in (tmp_path / SETTINGS_FILE).read_bytes()
    assert secret.encode() not in (tmp_path / KEY_FILE).read_bytes()
    assert read_environment(tmp_path / ".env", tmp_path / "absent.env", {})["GEMINI_API_KEY"] == secret
    if os.name == "posix":
        for name in (KEY_FILE, SETTINGS_FILE):
            assert stat.S_IMODE((tmp_path / name).stat().st_mode) == 0o600


def test_migration_preserves_settings_and_removes_plaintext(tmp_path):
    project = tmp_path / "project" / ".env"
    project.parent.mkdir()
    project.write_text('GEMINI_API_KEY=project-secret\nCUSTOM_SETTING=keep-me\n')
    user = tmp_path / "user" / ".env"
    user.parent.mkdir()
    user.write_text('GEMINI_API_KEY=user-secret\nLLM_MODEL=user-model\n')
    values = migrate_settings(user, project)
    assert values == {"GEMINI_API_KEY": "user-secret", "CUSTOM_SETTING": "keep-me", "LLM_MODEL": "user-model"}
    assert not project.exists() and not user.exists()
    assert read_settings(user.parent) == values
    assert migrate_settings(user, project) == values


def test_failed_migration_keeps_legacy_file(tmp_path, monkeypatch):
    from workfolio import local_settings
    legacy = tmp_path / ".env"
    legacy.write_text("GEMINI_API_KEY=keep-this-key\n")
    def fail(*args):
        raise OSError("disk full")
    monkeypatch.setattr(local_settings, "_private_write", fail)
    with pytest.raises(OSError):
        migrate_settings(legacy)
    assert legacy.read_text() == "GEMINI_API_KEY=keep-this-key\n"


def test_missing_key_and_corrupt_store_fail_without_overwriting(tmp_path):
    save_settings(tmp_path, {"GEMINI_API_KEY": "private-secret"})
    path = tmp_path / SETTINGS_FILE
    encrypted = path.read_bytes()
    key = (tmp_path / KEY_FILE).read_bytes()
    (tmp_path / KEY_FILE).unlink()
    with pytest.raises(ValueError, match="Cannot unlock"):
        save_settings(tmp_path, {"GEMINI_API_KEY": "replacement"})
    assert path.read_bytes() == encrypted and not (tmp_path / KEY_FILE).exists()
    (tmp_path / KEY_FILE).write_bytes(key)
    path.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="Cannot decrypt"):
        save_settings(tmp_path, {"GEMINI_API_KEY": "replacement"})
    assert path.read_bytes() == b"corrupt"



def test_runtime_loads_saved_keys_without_a_project_env(tmp_path, monkeypatch):
    from workfolio import config
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / "user" / ".env")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.delenv("GEMINI_API_KEY")
    save_settings(config.ENV_PATH.parent, {"GEMINI_API_KEY": "persisted-key"})
    config.load_env()
    assert os.environ["GEMINI_API_KEY"] == "persisted-key"
    assert not config.ENV_PATH.exists()
