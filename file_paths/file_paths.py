import argparse
import re
from collections.abc import Sequence
from pathlib import PurePath, PureWindowsPath, PurePosixPath
import shlex
import sys
from typing import Literal


_WIN_DRIVE: re.Pattern[str] = re.compile(r'^[A-Za-z]:[\\/]')
_UNC: re.Pattern[str] = re.compile(r'^\\\\[^\\/]+[\\/]+[^\\/]+')   # \\server\share
_EXTENDED: re.Pattern[str] = re.compile(r'^\\\\[?.]\\')            # \\?\C:\... , \\.\PIPE\...

Flavor = Literal['windows', 'posix']


def as_pure_path(s: str) -> PureWindowsPath | PurePosixPath:
    if _EXTENDED.match(s) or _UNC.match(s) or _WIN_DRIVE.match(s):
        return PureWindowsPath(s)
    if s.startswith('/'):
        return PurePosixPath(s)
    # relative and no drive letter: fall back on separator evidence
    if '\\' in s and '/' not in s:
        return PureWindowsPath(s)
    return PurePosixPath(s)


def split_paths(s: str) -> list[str]:
    lex: shlex.shlex = shlex.shlex(s, posix=True)
    lex.whitespace_split = True
    lex.escape = ''
    lex.commenters = ''
    return list(lex)


def flavor(p: PurePath) -> Flavor:
    return 'windows' if isinstance(p, PureWindowsPath) else 'posix'


def main(argv: Sequence[str] | None = None) -> PureWindowsPath | PurePosixPath:
    ap: argparse.ArgumentParser = argparse.ArgumentParser(
        prog='fd',
        description='Parse a path string into a pathlib pure path.',
    )
    _ = ap.add_argument('path', help='path string to parse (windows, posix, unc or extended)')
    args: argparse.Namespace = ap.parse_args(argv)
    path: str = args.path
    return as_pure_path(path)


def cli(argv: Sequence[str] | None = None) -> int:
    p: PurePath = main(argv)
    print(f'path:   {p}')
    print(f'flavor: {flavor(p)}')
    return 0


if __name__ == '__main__':
    sys.exit(cli())
