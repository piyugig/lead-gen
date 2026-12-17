"""The compose files pass every operator-facing Google Places setting through.

DEPLOYMENT.md section 4.4 tells Docker users to set these four in .env. A variable
the compose file does not list never reaches the container, so the documented
setting would silently do nothing.
"""

from __future__ import annotations

import re

import pytest
import yaml

from app.core.config import GooglePlacesSection
from app.core.constants import PROJECT_ROOT

pytestmark = pytest.mark.unit

_DOCUMENTED = ("enabled", "api_key", "max_requests_per_day", "max_pages")
_FALLBACK = re.compile(r"^\$\{(?P<name>\w+):-(?P<default>[^}]*)\}$")


@pytest.mark.parametrize("compose_file", ["docker-compose.yml", "docker-compose.server.yml"])
def test_every_documented_places_setting_reaches_the_container(compose_file: str) -> None:
    compose = yaml.safe_load((PROJECT_ROOT / compose_file).read_text(encoding="utf-8"))
    environments = [svc.get("environment", {}) for svc in compose["services"].values()]
    env = next(e for e in environments if "LG_GOOGLE_PLACES__ENABLED" in e)
    defaults = GooglePlacesSection()

    for field in _DOCUMENTED:
        name = f"LG_GOOGLE_PLACES__{field.upper()}"
        assert name in env, f"{compose_file} does not pass {name} through"
        match = _FALLBACK.match(str(env[name]))
        assert match is not None and match["name"] == name
        # The compose fallback always wins over YAML, so it must equal the default.
        expected = getattr(defaults, field)
        expected_text = str(expected).lower() if isinstance(expected, bool) else str(expected)
        assert match["default"] == expected_text
