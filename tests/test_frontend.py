"""Check the buildless module graph and syntax without browser/network access."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1] / 'src' / 'workfolio' / 'web'
FILES = sorted(ROOT.glob('*.js')) + sorted((ROOT / 'screens').glob('*.js'))


def exports(source):
    names = set(re.findall(r'export\s+(?:async\s+)?function\s+(\w+)', source))
    for block in re.findall(r'export\s*\{([^}]+)\}', source):
        names.update(part.strip().split(' as ')[-1] for part in block.split(',') if part.strip())
    return names


def test_all_browser_module_imports_resolve_to_packaged_exports():
    import tomllib
    metadata = tomllib.loads((Path(__file__).parents[1] / 'pyproject.toml').read_text())
    patterns = metadata['tool']['hatch']['build']['artifacts']
    for path in FILES:
        assert any(path.match(pattern) for pattern in patterns), path
        for names, target in re.findall(r'import\s*\{([^}]+)\}\s*from\s*[\'"]([^\'"]+)[\'"]', path.read_text()):
            destination = (path.parent / target).resolve()
            assert destination.is_relative_to(ROOT) and destination.is_file(), (path, target)
            available = exports(destination.read_text())
            assert all(name.strip().split(' as ')[0] in available for name in names.split(',') if name.strip()), (path, target)


@pytest.mark.skipif(not shutil.which('node'), reason='Node is optional for Python-only development')
def test_browser_modules_have_valid_javascript_syntax():
    for path in FILES:
        result = subprocess.run(['node', '--input-type=module', '--check'], input=path.read_text(),
                                text=True, capture_output=True)
        assert result.returncode == 0, f'{path}: {result.stderr}'
