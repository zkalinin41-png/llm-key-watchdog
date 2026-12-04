"""Shared paths."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture
def fixture_json():
    def _load(relative: str) -> object:
        return json.loads((FIXTURES / relative).read_text(encoding="utf-8"))

    return _load
