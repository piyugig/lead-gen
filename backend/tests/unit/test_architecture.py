"""Executable architecture rules.

Clean architecture is a set of promises about which layer may import which. A
promise that nothing checks is a promise that erodes -- usually at 6pm on a
Friday, when importing SQLAlchemy into the domain is the fastest way to ship.

These tests make the layering a build failure instead of a code-review argument.
They parse the import statements of every module with `ast`, so they are fast
and require nothing to be installed.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.core.constants import PROJECT_ROOT

pytestmark = pytest.mark.unit

APP_ROOT: Path = PROJECT_ROOT / "backend" / "app"

# Third-party packages the domain layer is forbidden to depend on. The domain is
# plain Python: no web framework, no ORM, no browser driver, not even Pydantic.
FORBIDDEN_IN_DOMAIN: frozenset[str] = frozenset(
    {
        "fastapi",
        "starlette",
        "pydantic",
        "pydantic_settings",
        "sqlalchemy",
        "alembic",
        "playwright",
        "bs4",
        "httpx",
        "requests",
        "uvicorn",
        "yaml",
    }
)


def _iter_modules(package: Path) -> list[Path]:
    return sorted(path for path in package.rglob("*.py") if path.name != "__pycache__")


def _imported_roots(module: Path) -> set[str]:
    """The top-level package name of every import in a module."""
    tree = ast.parse(module.read_text(encoding="utf-8"), filename=str(module))
    roots: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split(".")[0])
        # A relative import (level > 0) cannot leave the current package.
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])

    return roots


def _imported_app_modules(module: Path) -> set[str]:
    """Every `app.*` module imported, as a dotted path."""
    tree = ast.parse(module.read_text(encoding="utf-8"), filename=str(module))
    imports: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names if alias.name.startswith("app."))
        elif (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module
            and node.module.startswith("app.")
        ):
            imports.add(node.module)

    return imports


class TestDomainPurity:
    """The domain layer depends on nothing but the standard library."""

    def test_the_domain_imports_no_third_party_package(self) -> None:
        violations: list[str] = []

        for module in _iter_modules(APP_ROOT / "domain"):
            forbidden = _imported_roots(module) & FORBIDDEN_IN_DOMAIN
            if forbidden:
                relative = module.relative_to(PROJECT_ROOT)
                violations.append(f"{relative} imports {', '.join(sorted(forbidden))}")

        assert not violations, (
            "The domain layer must be plain Python. Move the dependency behind a port:\n  "
            + "\n  ".join(violations)
        )

    def test_the_domain_imports_no_other_application_layer(self) -> None:
        violations: list[str] = []

        for module in _iter_modules(APP_ROOT / "domain"):
            for imported in _imported_app_modules(module):
                if not imported.startswith("app.domain"):
                    relative = module.relative_to(PROJECT_ROOT)
                    violations.append(f"{relative} imports {imported}")

        assert not violations, (
            "The domain layer sits at the centre; the dependency arrow points inwards "
            "only:\n  " + "\n  ".join(violations)
        )


class TestModuleIsolation:
    """A feature module never reaches into another feature module's internals."""

    def test_modules_do_not_import_each_other(self) -> None:
        modules_root = APP_ROOT / "modules"
        violations: list[str] = []

        for module in _iter_modules(modules_root):
            owning_package = module.relative_to(modules_root).parts[0]

            for imported in _imported_app_modules(module):
                if not imported.startswith("app.modules."):
                    continue
                other = imported.split(".")[2]
                if other != owning_package:
                    relative = module.relative_to(PROJECT_ROOT)
                    violations.append(f"{relative} imports {imported}")

        assert not violations, (
            "Feature modules must not import one another. Communicate through the domain "
            "layer (or, later, the event bus):\n  " + "\n  ".join(violations)
        )

    def test_modules_do_not_import_the_api_layer(self) -> None:
        violations: list[str] = []

        for module in _iter_modules(APP_ROOT / "modules"):
            for imported in _imported_app_modules(module):
                if imported.startswith("app.api"):
                    relative = module.relative_to(PROJECT_ROOT)
                    violations.append(f"{relative} imports {imported}")

        assert not violations, (
            "A feature module must not know it is being driven over HTTP:\n  "
            + "\n  ".join(violations)
        )


class TestApiLayer:
    """The HTTP layer translates; it does not decide."""

    def test_the_api_does_not_import_infrastructure_directly(self) -> None:
        # Routes receive collaborators from the container, so they depend on the
        # port, never on the adapter. Violating this is how a route ends up with
        # a hardcoded SQLAlchemy session and stops being testable.
        violations: list[str] = []

        for module in _iter_modules(APP_ROOT / "api"):
            for imported in _imported_app_modules(module):
                if imported.startswith("app.infrastructure"):
                    relative = module.relative_to(PROJECT_ROOT)
                    violations.append(f"{relative} imports {imported}")

        assert not violations, (
            "The API layer must depend on ports and services, not on adapters:\n  "
            + "\n  ".join(violations)
        )


class TestCoreLayer:
    """`core` is imported by everyone, so it may import almost no one."""

    def test_core_does_not_import_the_api_or_infrastructure(self) -> None:
        violations: list[str] = []

        for module in _iter_modules(APP_ROOT / "core"):
            for imported in _imported_app_modules(module):
                if imported.startswith(("app.api", "app.infrastructure")):
                    relative = module.relative_to(PROJECT_ROOT)
                    violations.append(f"{relative} imports {imported}")

        # `core.container` is the composition root and is *allowed* to import
        # modules and adapters -- that is its entire job. Everything else in core
        # must stay clean, and nothing in core may import the API layer.
        real_violations = [
            violation
            for violation in violations
            if "container.py" not in violation or "app.api" in violation
        ]

        assert not real_violations, (
            "Only the composition root (core/container.py) may wire adapters, and nothing "
            "in core may import the API layer:\n  " + "\n  ".join(real_violations)
        )
