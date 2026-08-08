"""Immutable, environment-independent constants.

Anything that a user might reasonably want to change belongs in `config/`,
not here. This module is strictly for values that are structural facts about
the project (where the root is, what the env-var prefix is), never for tunables.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

# ---------------------------------------------------------------------------
# Filesystem anchors
# ---------------------------------------------------------------------------
# This file lives at <root>/backend/app/core/constants.py, so the project root
# is four levels up. Deriving it from __file__ (rather than the process CWD)
# means the app behaves identically whether it is launched from the repo root,
# from backend/, or by an IDE with an arbitrary working directory.
PROJECT_ROOT: Final[Path] = Path(__file__).resolve().parents[3]

CONFIG_DIR: Final[Path] = PROJECT_ROOT / "config"
DEFAULT_CONFIG_FILE: Final[Path] = CONFIG_DIR / "default.yaml"
ENV_FILE: Final[Path] = PROJECT_ROOT / ".env"

# ---------------------------------------------------------------------------
# Configuration binding
# ---------------------------------------------------------------------------
ENV_PREFIX: Final[str] = "LG_"
ENV_NESTED_DELIMITER: Final[str] = "__"

# The one environment variable read before Settings exists, because it decides
# *which* environment-specific YAML file Settings should layer in.
ENVIRONMENT_ENV_VAR: Final[str] = f"{ENV_PREFIX}APP{ENV_NESTED_DELIMITER}ENVIRONMENT"

# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
API_V1_PREFIX: Final[str] = "/api/v1"
REQUEST_ID_HEADER: Final[str] = "X-Request-ID"
RESPONSE_TIME_HEADER: Final[str] = "X-Response-Time-Ms"

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
LOGGER_NAMESPACE: Final[str] = "app"

# Third-party loggers whose handlers we take over so that every line in the
# process -- ours or uvicorn's -- goes through the same formatters and files.
MANAGED_LOGGERS: Final[tuple[str, ...]] = (
    "uvicorn",
    "uvicorn.error",
    "uvicorn.access",
)
