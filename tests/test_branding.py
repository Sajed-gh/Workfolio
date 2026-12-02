"""Brand metadata and existing-workspace compatibility."""
from pathlib import Path
import tomllib

from workfolio import config


def test_package_and_web_use_workfolio():
    root = Path(__file__).parents[1]
    metadata = tomllib.loads((root / 'pyproject.toml').read_text())
    assert metadata['project']['name'] == 'workfolio'
    assert metadata['project']['scripts']['workfolio'] == 'workfolio.cli:app'
    page = (root / 'src/workfolio/web/index.html').read_text()
    assert 'Workfolio' in page and 'ApplyPilot' not in page


def test_workspace_selection_preserves_existing_data(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    monkeypatch.delenv('WORKFOLIO_DIR', raising=False)
    monkeypatch.delenv('APPLYPILOT_DIR', raising=False)
    assert config.workspace_dir() == tmp_path / '.workfolio'
    legacy = tmp_path / '.applypilot'
    legacy.mkdir()
    assert config.workspace_dir() == legacy
    (tmp_path / '.workfolio').mkdir()
    assert config.workspace_dir() == tmp_path / '.workfolio'
    monkeypatch.setenv('APPLYPILOT_DIR', str(legacy))
    assert config.workspace_dir() == legacy
    monkeypatch.setenv('WORKFOLIO_DIR', str(tmp_path / 'chosen'))
    assert config.workspace_dir() == tmp_path / 'chosen'
