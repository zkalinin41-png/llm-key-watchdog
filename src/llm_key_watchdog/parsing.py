"""Small JSON helpers so provider parsers stay strict under mypy."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from llm_key_watchdog.errors import ProviderError


def as_dict(value: object, *, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ProviderError(f"{field} is not an object")
    return cast(dict[str, Any], value)


def as_list(value: object, *, field: str) -> list[Any]:
    if not isinstance(value, list):
        raise ProviderError(f"{field} is not a list")
    return value


def as_float(value: object, *, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ProviderError(f"{field} is not a number")
    try:
        return float(value)
    except ValueError as exc:
        raise ProviderError(f"{field} is not a number") from exc


def as_int(value: object, *, field: str, default: int = 0) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProviderError(f"{field} is not an integer")
    return int(value)


def opt_str(mapping: Mapping[str, Any], key: str) -> str:
    value = mapping.get(key)
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def json_object(payload: object, *, field: str) -> dict[str, Any]:
    return as_dict(payload, field=field)
