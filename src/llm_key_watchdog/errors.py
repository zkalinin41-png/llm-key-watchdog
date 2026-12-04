"""Error types raised by the watchdog."""

from __future__ import annotations


class WatchdogError(Exception):
    """Base error for expected failures."""


class ConfigError(WatchdogError):
    """The config file is missing a field or has a bad value."""


class ProviderError(WatchdogError):
    """A provider request failed or returned a payload we cannot use."""
