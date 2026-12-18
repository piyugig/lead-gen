"""Tests for the configuration system.

The layering rules are the whole value of this module, so they are what gets
tested: does an environment variable beat a YAML file, does a relative path
resolve against the project root, and does a bad value fail loudly at startup
rather than quietly at runtime?
"""

from __future__ import annotations

import traceback
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import (
    Environment,
    LogLevel,
    Settings,
    get_settings,
    reset_settings_cache,
)
from app.core.constants import PROJECT_ROOT
from app.core.exceptions import ConfigurationError

pytestmark = pytest.mark.unit


class TestLayering:
    def test_defaults_load_from_yaml(self, settings: Settings) -> None:
        assert settings.app.name == "Lead Generator"
        assert settings.server.host == "127.0.0.1"
        assert settings.server.port == 8000

    def test_environment_overlay_is_applied(self, settings: Settings) -> None:
        # config/test.yaml sets logging.level to WARNING, overriding the
        # default.yaml value of INFO.
        assert settings.app.environment is Environment.TEST
        assert settings.logging.level is LogLevel.WARNING

    def test_environment_variable_beats_yaml(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LG_SERVER__PORT", "9123")
        reset_settings_cache()

        assert Settings().server.port == 9123  # type: ignore[call-arg]

    def test_nested_delimiter_binds_the_right_section(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LG_LOGGING__LEVEL", "ERROR")
        reset_settings_cache()

        assert Settings().logging.level is LogLevel.ERROR  # type: ignore[call-arg]


class TestPathResolution:
    def test_relative_paths_resolve_against_the_project_root(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LG_PATHS__DATA_DIR", "data")
        reset_settings_cache()

        assert Settings().paths.data_dir == (PROJECT_ROOT / "data").resolve()  # type: ignore[call-arg]

    def test_absolute_paths_are_left_alone(
        self, settings: Settings, temp_paths: dict[str, Path]
    ) -> None:
        assert settings.paths.data_dir == temp_paths["data_dir"]

    def test_ensure_directories_creates_everything(self, settings: Settings) -> None:
        for directory in settings.paths.all_dirs():
            assert not directory.exists()

        settings.ensure_directories()

        for directory in settings.paths.all_dirs():
            assert directory.is_dir()

    def test_ensure_directories_is_idempotent(self, settings: Settings) -> None:
        settings.ensure_directories()
        settings.ensure_directories()  # must not raise

        assert settings.paths.data_dir.is_dir()


class TestSqliteFile:
    def test_in_memory_database_has_no_file(self, settings: Settings) -> None:
        # config/test.yaml uses an in-memory database.
        assert settings.sqlite_file() is None

    def test_relative_sqlite_path_resolves_against_the_root(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LG_DATABASE__URL", "sqlite+aiosqlite:///data/leads.db")
        reset_settings_cache()

        resolved = Settings().sqlite_file()  # type: ignore[call-arg]

        assert resolved == (PROJECT_ROOT / "data" / "leads.db").resolve()


class TestValidation:
    def test_an_invalid_port_is_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LG_SERVER__PORT", "70000")
        reset_settings_cache()

        with pytest.raises(ConfigurationError) as exc_info:
            get_settings()

        assert "server.port" in str(exc_info.value)

    def test_an_invalid_log_level_is_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LG_LOGGING__LEVEL", "CHATTY")
        reset_settings_cache()

        with pytest.raises(ConfigurationError):
            get_settings()

    def test_binding_to_a_public_interface_is_refused(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("LG_ALLOW_PUBLIC_BIND", raising=False)
        monkeypatch.setenv("LG_SERVER__HOST", "0.0.0.0")
        reset_settings_cache()

        with pytest.raises(ConfigurationError) as exc_info:
            get_settings()

        assert "LG_ALLOW_PUBLIC_BIND" in str(exc_info.value)

    def test_a_public_bind_is_allowed_with_the_explicit_opt_in(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LG_SERVER__HOST", "0.0.0.0")
        monkeypatch.setenv("LG_ALLOW_PUBLIC_BIND", "1")
        reset_settings_cache()

        assert get_settings().server.host == "0.0.0.0"

    def test_an_unknown_environment_is_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LG_APP__ENVIRONMENT", "staging")
        reset_settings_cache()

        with pytest.raises(ConfigurationError) as exc_info:
            get_settings()

        assert "staging" in str(exc_info.value)


class TestProxySection:
    """The proxy is off by default, and a misconfigured one fails loudly (M6, P4.2)."""

    def test_proxying_is_off_by_default(self, settings: Settings) -> None:
        assert settings.proxy.enabled is False
        assert settings.proxy.server == ""

    def test_the_default_scopes_cover_the_ban_risk_but_not_openstreetmap(
        self, settings: Settings
    ) -> None:
        # Browser + enrichment are what a hosted IP gets banned for; Nominatim and
        # Overpass want a stable identifiable caller instead.
        assert settings.proxy.use_for_browser is True
        assert settings.proxy.use_for_enrichment is True
        assert settings.proxy.use_for_openstreetmap is False

    def test_enabling_without_a_server_is_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Falling back to a direct connection here would be the worst outcome: the
        # operator believes traffic is proxied while the server IP is exposed.
        monkeypatch.setenv("LG_PROXY__ENABLED", "true")
        reset_settings_cache()

        with pytest.raises(ConfigurationError) as exc_info:
            get_settings()

        assert "proxy.server" in str(exc_info.value)

    def test_a_socks_proxy_is_rejected_at_load(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Chromium cannot authenticate SOCKS and httpx needs an extra dependency,
        # so this has to fail here rather than mid-scrape.
        monkeypatch.setenv("LG_PROXY__ENABLED", "true")
        monkeypatch.setenv("LG_PROXY__SERVER", "socks5://gateway.test:1080")
        reset_settings_cache()

        with pytest.raises(ConfigurationError) as exc_info:
            get_settings()

        assert "scheme" in str(exc_info.value)

    def test_credentials_embedded_in_the_server_are_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Playwright takes credentials separately; accepting them inline would
        # silently drop the authentication for browser traffic.
        monkeypatch.setenv("LG_PROXY__ENABLED", "true")
        monkeypatch.setenv("LG_PROXY__SERVER", "http://user:pass@gateway.test:8000")
        reset_settings_cache()

        with pytest.raises(ConfigurationError) as exc_info:
            get_settings()

        assert "credentials" in str(exc_info.value)

    def test_a_server_without_a_host_is_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LG_PROXY__ENABLED", "true")
        monkeypatch.setenv("LG_PROXY__SERVER", "http://")
        reset_settings_cache()

        with pytest.raises(ConfigurationError) as exc_info:
            get_settings()

        assert "host" in str(exc_info.value)

    @pytest.mark.parametrize(
        "server",
        [
            "socks5://alice:s3cretPass@proxy.example:1080",  # bad scheme, checked first
            "http://alice:s3cretPass@",  # no host, checked before credentials
            "alice:s3cretPass@proxy.example:1080",  # no scheme at all
        ],
        ids=["bad-scheme", "no-host", "no-scheme"],
    )
    def test_a_rejected_server_never_echoes_its_credentials(
        self, monkeypatch: pytest.MonkeyPatch, server: str
    ) -> None:
        # Round 4 review: the scheme and host messages put the raw value in the
        # startup error, so inline credentials were printed and logged.
        monkeypatch.setenv("LG_PROXY__ENABLED", "true")
        monkeypatch.setenv("LG_PROXY__SERVER", server)
        reset_settings_cache()

        with pytest.raises(ConfigurationError) as exc_info:
            get_settings()

        output = "".join(traceback.format_exception(exc_info.value))
        output += repr(getattr(exc_info.value, "details", None))
        assert "proxy.server" in output
        assert "s3cretPass" not in output
        assert "alice" not in output

    def test_a_valid_proxy_loads(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LG_PROXY__ENABLED", "true")
        monkeypatch.setenv("LG_PROXY__SERVER", "http://gateway.test:8000")
        monkeypatch.setenv("LG_PROXY__USERNAME", "tenant")
        monkeypatch.setenv("LG_PROXY__PASSWORD", "secret")
        reset_settings_cache()

        proxy = get_settings().proxy

        assert proxy.enabled is True
        assert proxy.server == "http://gateway.test:8000"
        assert proxy.username == "tenant"
        assert proxy.password == "secret"


class TestCaching:
    def test_settings_are_cached(self) -> None:
        assert get_settings() is get_settings()

    def test_resetting_the_cache_reloads(self, monkeypatch: pytest.MonkeyPatch) -> None:
        first = get_settings()
        monkeypatch.setenv("LG_SERVER__PORT", "8123")
        reset_settings_cache()
        second = get_settings()

        assert first is not second
        assert second.server.port == 8123

    def test_settings_are_immutable(self, settings: Settings) -> None:
        with pytest.raises(ValidationError, match=r"frozen"):
            settings.server.port = 9999


class TestConfigFilesExist:
    """The YAML layers are part of the deliverable; a missing one is a broken build."""

    @pytest.mark.parametrize(
        "filename",
        ["default.yaml", "development.yaml", "production.yaml", "test.yaml"],
    )
    def test_config_file_is_present(self, filename: str) -> None:
        path: Path = PROJECT_ROOT / "config" / filename
        assert path.is_file(), f"Missing configuration layer: {path}"
