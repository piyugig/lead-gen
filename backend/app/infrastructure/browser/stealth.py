"""Anti-detection (stealth) for the browser engine.

A headless browser advertises itself in a dozen small ways; a target that reads
those tells serves a CAPTCHA. This module applies a coherent, *config-driven*
baseline that removes the most obvious ones. Every measure is gated on
`stealth_enabled` and every value comes from configuration -- nothing here is
hardcoded on/off, and nothing here is provider-aware. Stealth is uniform across
every provider, exactly like a real browser's fingerprint is uniform across the
sites it visits.

The philosophy is *coherence over aggression*: a single current, self-consistent
fingerprint (a real user agent, a locale that matches the timezone, `webdriver`
absent) beats elaborate spoofing that is itself detectable when it slips. So the
patch set is deliberately small and well understood.

The functions are pure -- they take the handful of settings they need and return
the launch flags, context options, and init scripts to apply -- so the whole
policy is unit-testable without launching a browser. The adapter is what calls
Playwright with the results.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

# Injected into every page before its own scripts run. Removing the
# `navigator.webdriver` flag is the single highest-signal tell to hide; kept as
# belt-and-suspenders regardless of what launch flags already do.
_REMOVE_WEBDRIVER = "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"

STEALTH_INIT_SCRIPTS: tuple[str, ...] = (_REMOVE_WEBDRIVER,)


def launch_args(*, enabled: bool, args: Sequence[str]) -> list[str]:
    """The Chromium launch flags to apply, or none when stealth is disabled.

    The flags themselves are configuration (`ScrapingSection.launch_args`), so
    the fingerprint is tunable without a code change.
    """
    return list(args) if enabled else []


def context_options(*, timezone_id: str, enabled: bool) -> dict[str, Any]:
    """Stealth-specific keyword arguments for `browser.new_context`.

    Currently just a coherent timezone (kept consistent with the locale the
    adapter already sets); an empty dict when stealth is off, so the browser's
    default is left untouched.
    """
    return {"timezone_id": timezone_id} if enabled else {}


def init_scripts(*, enabled: bool) -> tuple[str, ...]:
    """The JS patches to inject at context creation, empty when stealth is off."""
    return STEALTH_INIT_SCRIPTS if enabled else ()
