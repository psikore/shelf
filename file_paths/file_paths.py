import argparse
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePath, PureWindowsPath, PurePosixPath
import shlex
import sys
from typing import Literal


_WIN_DRIVE: re.Pattern[str] = re.compile(r'^[A-Za-z]:[\\/]')
_UNC: re.Pattern[str] = re.compile(r'^\\\\[^\\/]+[\\/]+[^\\/]+')   # \\server\share
_EXTENDED: re.Pattern[str] = re.compile(r'^\\\\[?.]\\')            # \\?\C:\... , \\.\PIPE\...

_BARE_DRIVE: re.Pattern[str] = re.compile(r'^[A-Za-z]:$')          # C:
_EXTENSION: re.Pattern[str] = re.compile(r'^[^\\/:*?"<>|]+\.[A-Za-z0-9]{1,8}$')   # notes.txt
_URL: re.Pattern[str] = re.compile(r'^[A-Za-z][A-Za-z0-9+.\-]*://')
_INT: re.Pattern[str] = re.compile(r'^[+-]?\d+$')
_HEX: re.Pattern[str] = re.compile(r'^[+-]?0[xX][0-9A-Fa-f]+$')
_FLOAT: re.Pattern[str] = re.compile(r'^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$')

_DASH_FLAG: re.Pattern[str] = re.compile(r'^--?[A-Za-z?][\w-]*$')          # -v --verbose -Force
_SLASH_FLAG: re.Pattern[str] = re.compile(r'^/[A-Za-z?][A-Za-z0-9]*$')     # /c /S /?
_DASH_ATTACHED: re.Pattern[str] = re.compile(r'^(--?[A-Za-z][\w-]*)[=:](.*)$', re.DOTALL)
_SLASH_ATTACHED: re.Pattern[str] = re.compile(r'^(/[A-Za-z?][A-Za-z0-9]*)[=:](.*)$', re.DOTALL)

Flavor = Literal['windows', 'posix']
Kind = Literal['flag', 'number', 'path', 'url', 'text']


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


def split_command_line(s: str) -> list[str]:
    """Tokenise a Windows command line the way CommandLineToArgvW does.

    shlex (see split_paths) applies POSIX rules, which disagree with Windows on
    backslashes and on doubled quotes -- the wrong tokeniser for anything that
    came out of a process-creation event.  Assumes `s` holds argv[1:]; argv[0]
    follows different quoting rules, so strip the image name before calling.
    """
    args: list[str] = []
    buf: list[str] = []
    i: int = 0
    n: int = len(s)
    in_quotes: bool = False
    started: bool = False
    while i < n:
        c: str = s[i]
        if c in ' \t' and not in_quotes:
            if started:
                args.append(''.join(buf))
                buf.clear()
                started = False
            i += 1
            continue
        started = True
        if c == '\\':
            j: int = i
            while j < n and s[j] == '\\':
                j += 1
            runs: int = j - i
            if j < n and s[j] == '"':
                # 2n backslashes + " -> n backslashes and the quote toggles;
                # 2n+1 -> n backslashes and a literal quote.
                buf.append('\\' * (runs // 2))
                if runs % 2:
                    buf.append('"')
                    j += 1
            else:
                buf.append('\\' * runs)
            i = j
            continue
        if c == '"':
            if in_quotes and i + 1 < n and s[i + 1] == '"':
                buf.append('"')       # "" inside a quoted run is a literal quote
                i += 2
                continue
            in_quotes = not in_quotes
            i += 1
            continue
        buf.append(c)
        i += 1
    if started:
        args.append(''.join(buf))
    return args


def looks_like_path(s: str) -> bool:
    """Whether `s` carries positive evidence of being a path.

    as_pure_path always answers "which flavour"; this answers "is it one at
    all", which is the question that matters once non-path arguments are in
    the mix.  Callers should strip flags first -- a switch like /c is
    indistinguishable from a short POSIX path here.
    """
    if not s:
        return False
    if _URL.match(s):
        return False
    if _EXTENDED.match(s) or _UNC.match(s) or _WIN_DRIVE.match(s) or _BARE_DRIVE.match(s):
        return True
    if '\\' in s or '/' in s:
        return True
    if s in ('.', '..') or s.startswith('~'):
        return True
    return bool(_EXTENSION.match(s))


def _as_number(s: str) -> int | float | None:
    if _HEX.match(s):
        return int(s, 16)
    if _INT.match(s):
        return int(s)
    if _FLOAT.match(s):
        return float(s)
    return None


@dataclass(frozen=True)
class Arg:
    """One token, tagged with what it appears to be."""

    raw: str
    kind: Kind
    path: PureWindowsPath | PurePosixPath | None = None
    number: int | float | None = None
    name: str | None = None      # flag name, dashes/slash stripped
    value: str | None = None     # text after = or : in an attached-value flag


def classify(s: str, *, slash_flags: bool = True) -> Arg:
    """Tag a single token.  Order matters: numbers and flags win over paths."""
    number: int | float | None = _as_number(s)
    if number is not None:
        return Arg(raw=s, kind='number', number=number)
    if _URL.match(s):
        return Arg(raw=s, kind='url')

    attached: re.Match[str] | None = _DASH_ATTACHED.match(s)
    if attached is None and slash_flags:
        attached = _SLASH_ATTACHED.match(s)
    if attached is not None:
        value: str = attached.group(2)
        return Arg(
            raw=s,
            kind='flag',
            name=attached.group(1).lstrip('-/'),
            value=value,
            path=as_pure_path(value) if looks_like_path(value) else None,
        )

    if _DASH_FLAG.match(s) or (slash_flags and _SLASH_FLAG.match(s)):
        return Arg(raw=s, kind='flag', name=s.lstrip('-/'))
    if looks_like_path(s):
        return Arg(raw=s, kind='path', path=as_pure_path(s))
    return Arg(raw=s, kind='text')


def split_args(s: str, *, windows: bool = True, slash_flags: bool = True) -> list[Arg]:
    """Tokenise a mixed argument string and tag each token."""
    tokens: list[str] = split_command_line(s) if windows else split_paths(s)
    return [classify(t, slash_flags=slash_flags) for t in tokens]


def paths_in(s: str, *, windows: bool = True,
             slash_flags: bool = True) -> list[PureWindowsPath | PurePosixPath]:
    """Just the paths, including those attached to flags like --out=C:\\tmp."""
    return [a.path for a in split_args(s, windows=windows, slash_flags=slash_flags)
            if a.path is not None]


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
