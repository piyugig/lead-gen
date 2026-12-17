"""Dependencies whose next major/minor release is known to break this code are capped.

A fresh Docker build resolves the newest release allowed by pyproject.toml, so an
open range is a startup failure waiting for the next upload.
"""

from __future__ import annotations

import tomllib

import pytest

from app.core.constants import PROJECT_ROOT

pytestmark = pytest.mark.unit


def _requirement(name: str) -> str:
    pyproject = tomllib.loads((PROJECT_ROOT / "backend" / "pyproject.toml").read_text("utf-8"))
    for requirement in pyproject["project"]["dependencies"]:
        if requirement.split(">", 1)[0].split("<", 1)[0].split("[", 1)[0].strip() == name:
            return str(requirement)
    raise AssertionError(f"{name} is not a dependency")


def test_selectolax_stays_below_1() -> None:
    # selectolax 1.0 turned `selectolax.parser` into a module that raises ImportError.
    assert "<1" in _requirement("selectolax")


def test_playwright_is_capped_at_a_tested_release() -> None:
    # Driver-death detection depends on Playwright's error types (TargetClosedError).
    assert "<1.67" in _requirement("playwright")
