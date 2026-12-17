"""Keep generated test data on the project's own volume, below test/."""
import os
from pathlib import Path
import tempfile

ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = ROOT/'test'


def _local(path):
    folder = Path(path).resolve()
    allow_c = os.environ.get('XZLUA_ALLOW_C_DRIVE') == '1' or os.environ.get('GITHUB_ACTIONS') == 'true'
    if (not allow_c and folder.drive.upper() == 'C:') or not folder.is_relative_to(TEST_ROOT):
        raise ValueError(
            f'test output must stay physically under {TEST_ROOT} on a non-C: volume '
            f'(set XZLUA_ALLOW_C_DRIVE=1 on single-drive Windows hosts), got {folder}'
        )
    return folder


def work_directory(path, source=None):
    # Check the unresolved project boundary against the final target. Comparing
    # two resolved paths would accept test/ itself being a junction to C:.
    _local(TEST_ROOT)
    folder = _local(path)
    if source is not None and folder.is_relative_to(Path(source).resolve()):
        raise ValueError('test output cannot be inside the reference source')
    if os.name == 'nt':
        temp = _local(TEST_ROOT/'tmp')
        caches = {key: str(_local(TEST_ROOT/'cache'/name)) for key, name in (
            ('UPM_CACHE_ROOT', 'upm'), ('BEE_CACHE_DIRECTORY', 'bee'),
            ('UNITY_GI_CACHE', 'gi'), ('NUGET_PACKAGES', 'nuget'), ('DOTNET_CLI_HOME', 'dotnet'))}
        temp.mkdir(parents=True, exist_ok=True)
        os.environ.update(caches)
        for key in ('TEMP', 'TMP', 'TMPDIR'):
            current = os.environ.get(key)
            if not current or not Path(current).resolve().is_relative_to(TEST_ROOT):
                os.environ[key] = str(temp)
    return folder


def scratch():
    work_directory(TEST_ROOT).mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=TEST_ROOT)
