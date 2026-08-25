import importlib.util
from collections.abc import Callable, Sequence
from importlib.machinery import ModuleSpec
from pathlib import Path, PurePath, PureWindowsPath, PurePosixPath
from types import ModuleType

import pytest

from file_paths import (
    Arg,
    Flavor,
    Kind,
    as_pure_path,
    classify,
    cli,
    flavor,
    looks_like_path,
    paths_in,
    split_args,
    split_command_line,
    split_paths,
)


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


# --- mixed argument strings -------------------------------------------------

@pytest.mark.parametrize('s', [
    r'C:\Windows\System32',
    r'\\server\share\x.dll',
    '/etc/passwd',
    r'rel\sub\thing.exe',
    'notes.txt',
    'C:',
    '.',
    '..',
    '~',
    r'%TEMP%\dropper.exe',
])
def test_looks_like_path_true(s: str) -> None:
    assert looks_like_path(s) is True


@pytest.mark.parametrize('s', [
    '',
    '42',
    'verbose',
    'https://example.com/payload',
    'SeDebugPrivilege',
    '%TEMP%',
])
def test_looks_like_path_false(s: str) -> None:
    assert looks_like_path(s) is False


@pytest.mark.parametrize('s, kind', [
    (r'C:\Windows\System32\cmd.exe', 'path'),
    ('42', 'number'),
    ('-17', 'number'),
    ('0x41414141', 'number'),
    ('3.5', 'number'),
    ('--verbose', 'flag'),
    ('-v', 'flag'),
    ('/c', 'flag'),
    ('/?', 'flag'),
    ('https://example.com/x', 'url'),
    ('SeDebugPrivilege', 'text'),
])
def test_classify_kind(s: str, kind: Kind) -> None:
    assert classify(s).kind == kind


def test_classify_negative_number_beats_flag() -> None:
    a: Arg = classify('-5')
    assert a.kind == 'number' and a.number == -5


def test_classify_hex_value() -> None:
    assert classify('0x41').number == 0x41


def test_classify_attached_value_path() -> None:
    a: Arg = classify(r'--out=C:\tmp\loot.bin')
    assert a.kind == 'flag'
    assert a.name == 'out'
    assert a.value == r'C:\tmp\loot.bin'
    assert a.path == PureWindowsPath(r'C:\tmp\loot.bin')


def test_classify_attached_value_non_path() -> None:
    a: Arg = classify('--level=3')
    assert a.kind == 'flag' and a.name == 'level' and a.value == '3'
    assert a.path is None


def test_classify_slash_attached_value() -> None:
    a: Arg = classify(r'/out:D:\dump\lsass.dmp')
    assert a.kind == 'flag' and a.name == 'out'
    assert a.path == PureWindowsPath(r'D:\dump\lsass.dmp')


def test_classify_url_is_not_a_path() -> None:
    a: Arg = classify('https://evil.test/a/b/c')
    assert a.kind == 'url' and a.path is None


def test_slash_flags_toggle() -> None:
    # /etc is genuinely ambiguous: a switch on Windows, a path on POSIX.
    assert classify('/etc', slash_flags=True).kind == 'flag'
    assert classify('/etc', slash_flags=False).kind == 'path'
    # a second separator settles it either way
    assert classify('/etc/passwd', slash_flags=True).kind == 'path'


def test_split_args_mixed() -> None:
    s: str = r'-n 5 --out=C:\tmp\x.bin "C:\Program Files\app.exe" /q \\srv\share\z.dll label'
    args: list[Arg] = split_args(s)
    assert [a.kind for a in args] == [
        'flag', 'number', 'flag', 'path', 'flag', 'path', 'text']
    assert args[1].number == 5
    assert args[3].raw == r'C:\Program Files\app.exe'


def test_paths_in_picks_up_attached_values() -> None:
    s: str = r'--out=C:\tmp\x.bin 42 \\srv\share\z.dll --verbose /etc/passwd'
    assert paths_in(s) == [
        PureWindowsPath(r'C:\tmp\x.bin'),
        PureWindowsPath(r'\\srv\share\z.dll'),
        PurePosixPath('/etc/passwd'),
    ]


def test_paths_in_skips_numbers_and_flags() -> None:
    assert paths_in('--verbose 42 0x1000 hello') == []


# --- CommandLineToArgvW tokenising -----------------------------------------

@pytest.mark.parametrize('s, expected', [
    (r'a b c', ['a', 'b', 'c']),
    (r'"C:\Program Files\app.exe" x', [r'C:\Program Files\app.exe', 'x']),
    # trailing backslashes stay literal when no quote follows
    (r'C:\tmp\ next', ['C:\\tmp\\', 'next']),
    # 2n backslashes + quote -> n backslashes, quote delimits
    (r'"a\\" b', ['a\\', 'b']),
    # 2n+1 backslashes + quote -> n backslashes and a literal quote
    (r'a\"b', ['a"b']),
    # doubled quote inside a quoted run is a literal quote
    (r'"a""b"', ['a"b']),
    ('', []),
    ('""', ['']),
])
def test_split_command_line(s: str, expected: list[str]) -> None:
    assert split_command_line(s) == expected


def test_split_command_line_beats_shlex_on_backslashes() -> None:
    # shlex keeps the UNC prefix only because escaping is disabled; the Windows
    # tokeniser gets there by the actual rules, including for quoted runs.
    s: str = r'"\\srv\share\a b\x.dll" 5'
    assert split_command_line(s) == [r'\\srv\share\a b\x.dll', '5']
