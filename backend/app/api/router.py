"""The API router tree.

Every versioned route is mounted here and nowhere else, so `main.py` includes a
single router and the set of live endpoints is readable at a glance.

Steps 3-5 add `search`, `results`, `export` and `providers` to this file --
one `include_router` line each.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import require_subscription
from app.api.v1 import categories, health, locations, providers, search
from app.core.constants import API_V1_PREFIX

api_router = APIRouter(prefix=API_V1_PREFIX)

# Every application route requires an authenticated caller with an active
# subscription (Milestone 6). `require_subscription` chains `require_principal`, so
# a missing/invalid token is 401 and an inactive/expired subscription is 402. Both
# are no-ops that yield the local user while auth.enabled is false, so a local run
# stays open. `/health` is deliberately left open -- the container healthcheck and
# uptime monitors must reach it without a token.
_gated = [Depends(require_subscription)]

api_router.include_router(health.router)
api_router.include_router(search.router, dependencies=_gated)
api_router.include_router(providers.router, dependencies=_gated)
api_router.include_router(locations.router, dependencies=_gated)
api_router.include_router(categories.router, dependencies=_gated)
