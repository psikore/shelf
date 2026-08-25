import importlib.util
from collections.abc import Callable, Sequence
from importlib.machinery import ModuleSpec
from pathlib import Path, PurePath, PureWindowsPath, PurePosixPath
from types import ModuleType

import pytest

from file_paths import Flavor, as_pure_path, cli, flavor, split_paths


def _load_entrypoint() -> ModuleType:
    # '__main__' is already bound to pytest's own entry module, so load the
    # file by path under a name of our own.
    src: Path = Path(__file__).with_name('__main__.py')
    spec: ModuleSpec | None = importlib.util.spec_from_file_location('file_paths_main', src)
    assert spec is not None and spec.loader is not None
    mod: ModuleType = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


main: Callable[[Sequence[str] | None], PureWindowsPath | PurePosixPath] = \
    _load_entrypoint().main


WINDOWS_PATHS: list[str] = [
    r'C:\Windows\System32',
    r'c:/users/boyle/notes.txt',
    r'D:\projects\psikore\shelf',
    r'\\server\share\folder\file.dll',
    r'\\?\C:\very\long\path',
    r'\\.\PIPE\lsass',
    r'relative\sub\thing.exe',
]

POSIX_PATHS: list[str] = [
    '/etc/passwd',
    '/var/log/syslog',
    '/',
    'relative/sub/thing.so',
    'bare_name',
    '',
    './x/../y',
]


@pytest.mark.parametrize('s', WINDOWS_PATHS)
def test_windows_paths(s: str) -> None:
    assert isinstance(as_pure_path(s), PureWindowsPath)


@pytest.mark.parametrize('s', POSIX_PATHS)
def test_posix_paths(s: str) -> None:
    assert isinstance(as_pure_path(s), PurePosixPath)


@pytest.mark.parametrize('s', WINDOWS_PATHS + POSIX_PATHS)
def test_main_matches_as_pure_path(s: str) -> None:
    p: PurePath = main([s])
    assert p == as_pure_path(s)
    assert type(p) is type(as_pure_path(s))


def test_main_parts() -> None:
    assert main([r'C:\Windows\System32']).parts == ('C:\\', 'Windows', 'System32')
    assert main(['/etc/passwd']).parts == ('/', 'etc', 'passwd')


def test_main_unc_drive() -> None:
    p: PurePath = main([r'\\server\share\folder\file.dll'])
    assert p.drive == r'\\server\share'
    assert p.name == 'file.dll'


def test_main_requires_arg() -> None:
    with pytest.raises(SystemExit):
        _ = main([])


@pytest.mark.parametrize('s', WINDOWS_PATHS)
def test_flavor_windows(s: str) -> None:
    assert flavor(as_pure_path(s)) == 'windows'


@pytest.mark.parametrize('s', POSIX_PATHS)
def test_flavor_posix(s: str) -> None:
    assert flavor(as_pure_path(s)) == 'posix'


@pytest.mark.parametrize('s, expected_flavor', [
    (r'C:\Windows\file.txt', 'windows'),
    (r'\\server\share\x.dll', 'windows'),
    ('/etc/passwd', 'posix'),
])
def test_cli_output(capsys: pytest.CaptureFixture[str], s: str,
                    expected_flavor: Flavor) -> None:
    assert cli([s]) == 0
    path_line: str
    flavor_line: str
    path_line, flavor_line = capsys.readouterr().out.splitlines()
    assert path_line == f'path:   {as_pure_path(s)}'
    assert flavor_line == f'flavor: {expected_flavor}'


def test_entrypoint_module_reexports_cli() -> None:
    mod: ModuleType = _load_entrypoint()
    assert mod.cli is cli


def test_split_paths_quoted() -> None:
    s: str = r'"C:\Program Files\app.exe" /etc/passwd rel\path'
    assert split_paths(s) == [r'C:\Program Files\app.exe', '/etc/passwd', r'rel\path']
