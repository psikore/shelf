import sys

try:
    from .file_paths import cli, main  # noqa: F401  (main re-exported for tests)
except ImportError:  # running as a script, not as a package
    from file_paths import cli, main  # noqa: F401

__all__ = ['cli', 'main']


if __name__ == '__main__':
    sys.exit(cli())
