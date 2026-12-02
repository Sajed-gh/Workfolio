"""Authenticated encryption for settings stored on this computer.

The local key is owner-readable on Unix, not a substitute for OS account or
full-disk security. Never return decrypted settings through the web API.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from dotenv import dotenv_values

SETTINGS_FILE = "settings.enc"
KEY_FILE = ".settings.key"
_LOCK = threading.RLock()


def _private_write(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".settings-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _cipher(directory: Path, *, create=False) -> Fernet:
    path = directory / KEY_FILE
    if create and not path.exists():
        directory.mkdir(parents=True, exist_ok=True)
        # Publish a fully written key without replacing another process's key.
        fd, temporary = tempfile.mkstemp(dir=directory, prefix=".settings-")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(Fernet.generate_key())
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(temporary, path)
            except FileExistsError:
                pass
        finally:
            Path(temporary).unlink(missing_ok=True)
    try:
        if os.name == "posix":
            path.chmod(0o600)
        return Fernet(path.read_bytes())
    except (OSError, ValueError):
        raise ValueError("Cannot unlock local settings. Restore the original settings key; no credentials were replaced.") from None


def read_settings(directory: Path) -> dict[str, str]:
    path = directory / SETTINGS_FILE
    if not path.exists():
        return {}
    try:
        data = json.loads(_cipher(directory).decrypt(path.read_bytes()))
        if not isinstance(data, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in data.items()):
            raise ValueError
        if os.name == "posix":
            path.chmod(0o600)
        return data
    except (InvalidToken, json.JSONDecodeError, UnicodeDecodeError, OSError):
        raise ValueError("Cannot decrypt local settings. Restore the original settings and key; no credentials were replaced.") from None


def save_settings(directory: Path, changes: dict[str, str]) -> dict[str, str]:
    with _LOCK:
        values = read_settings(directory)
        values.update(changes)
        cipher = _cipher(directory, create=True)
        _private_write(directory / SETTINGS_FILE, cipher.encrypt(json.dumps(values).encode()))
        return values


def migrate_settings(user_env: Path, project_env: Path | None = None) -> dict[str, str]:
    """Import legacy files, verifying encrypted persistence before deleting them.

    Saved settings win over legacy values. The user legacy file wins over the
    project file. An interrupted migration can safely be retried.
    """
    with _LOCK:
        directory = user_env.parent
        paths = list(dict.fromkeys(p for p in (project_env, user_env) if p is not None and p.is_file()))
        values = {}
        for path in paths:
            values.update({k: v for k, v in dotenv_values(path, interpolate=False).items() if v is not None})
        values.update(read_settings(directory))
        if paths:
            save_settings(directory, values)
            if read_settings(directory) != values:
                raise ValueError("Local settings migration could not be verified. Legacy files were kept.")
            for path in paths:
                path.unlink()
        return values
