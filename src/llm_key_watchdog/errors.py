"""Error types raised by the watchdog."""

from __future__ import annotations


class WatchdogError(Exception):
    """Base error for expected failures."""


class ConfigError(WatchdogError):
    """The config file is missing a field or has a bad value."""


class ProviderError(WatchdogError):
    """A provider request failed or returned a payload we cannot use."""


def io_reason(exc: BaseException) -> str:
    """One line for an OS or decode failure. No traceback and no file contents."""

    if isinstance(exc, FileNotFoundError):
        return "directory does not exist"
    if isinstance(exc, PermissionError):
        return "permission denied"
    if isinstance(exc, IsADirectoryError):
        return "path is a directory"
    if isinstance(exc, UnicodeDecodeError):
        return "file is not valid UTF-8"
    text = str(exc).strip()
    if not text:
        return exc.__class__.__name__
    return text.splitlines()[0][:200]
