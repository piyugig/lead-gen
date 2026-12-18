"""PR #1 round 4: the Places key check (N2) and secrets in startup errors (N3).

N2: a malformed key used to stop boot even with the provider off, where it is
never sent. N3: a rejected value was echoed in full (`input_value=...`) into the
startup traceback, so a malformed API key landed in the logs.
"""

from __future__ import annotations

import traceback
from collections.abc import Iterator

import pytest
from pydantic import ValidationError

from app.core.config import GooglePlacesSection, get_settings, reset_settings_cache
from app.core.exceptions import ConfigurationError

pytestmark = pytest.mark.unit

_BAD_KEY = "AIzaHiddenkeyMaterialé123"


@pytest.fixture(autouse=True)
def _fresh_settings() -> Iterator[None]:
    reset_settings_cache()
    yield
    reset_settings_cache()


def _full_traceback(exc: BaseException) -> str:
    """Everything a crash at startup would print: the whole chain, and `str`."""
    return "".join(traceback.format_exception(exc)) + str(exc) + repr(exc)


class TestKeyCheckedOnlyWhenEnabled:
    @pytest.mark.parametrize("key", ["AIza Key", "AIzaKéy", "AIza\x00Key"])
    def test_a_disabled_provider_never_stops_boot(self, key: str) -> None:
        assert GooglePlacesSection(enabled=False, api_key=key).enabled is False

    def test_an_enabled_provider_still_refuses_a_malformed_key(self) -> None:
        with pytest.raises(ValidationError, match="printable ASCII"):
            GooglePlacesSection(enabled=True, api_key="AIzaKéy")

    def test_a_disabled_provider_through_the_settings_starts(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LG_GOOGLE_PLACES__ENABLED", "false")
        monkeypatch.setenv("LG_GOOGLE_PLACES__API_KEY", _BAD_KEY)

        assert get_settings().google_places.enabled is False


class TestRejectedValuesAreNotEchoed:
    def test_a_malformed_key_never_appears_in_the_startup_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LG_GOOGLE_PLACES__ENABLED", "true")
        monkeypatch.setenv("LG_GOOGLE_PLACES__API_KEY", _BAD_KEY)

        with pytest.raises(ConfigurationError) as caught:
            get_settings()

        printed = _full_traceback(caught.value)
        assert "printable ASCII" in printed  # the reason is still reported
        assert "keyMaterial" not in printed

    def test_a_section_error_does_not_echo_its_input(self) -> None:
        with pytest.raises(ValidationError) as caught:
            GooglePlacesSection(enabled=True, api_key=_BAD_KEY)

        assert "keyMaterial" not in _full_traceback(caught.value)
