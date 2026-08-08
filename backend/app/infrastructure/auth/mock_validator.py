"""A development token validator: verifies a symmetric-key (HS256) JWT.

Stands in for the real NQD validator while NQD's OAuth endpoints and JWKS are being
wired up (Milestone 6, P2). It verifies the token's signature against a shared
secret and its expiry, then reads the identity claims. The production adapter will
verify an RS256 token against NQD's JWKS instead; both satisfy `TokenValidatorPort`,
so swapping them changes no application or route code.

**Never use HS256-with-a-shared-secret in production:** anyone holding the secret
can mint a valid token. It exists only so the authenticated API and the extension
login can be exercised end to end before NQD is available.
"""

from __future__ import annotations

import jwt

from app.core.logging_config import get_logger
from app.domain.auth import Principal
from app.domain.ports.auth import TokenValidatorPort

logger = get_logger(__name__)


class MockJwtValidator(TokenValidatorPort):
    """Verifies an HS256 JWT signed with a shared secret (development only)."""

    def __init__(self, *, secret: str, algorithm: str = "HS256") -> None:
        self._secret = secret
        self._algorithm = algorithm

    async def validate(self, token: str) -> Principal | None:
        try:
            claims = jwt.decode(
                token,
                self._secret,
                algorithms=[self._algorithm],
                # exp is verified automatically; requiring it (and sub) rejects a
                # token that simply omits them rather than silently accepting it.
                options={"require": ["sub", "exp"]},
            )
        except jwt.InvalidTokenError as exc:
            # Bad signature, expired, malformed, missing-required-claim -- all one
            # outcome (not authenticated). Logged at debug: a 401 is not an error.
            logger.debug("Rejected a bearer token.", extra={"reason": type(exc).__name__})
            return None

        user_id = claims.get("sub")
        email = claims.get("email")
        if not isinstance(user_id, str) or not user_id:
            logger.debug("Token has no usable subject claim.")
            return None
        if not isinstance(email, str) or not email:
            logger.debug("Token is missing the email claim.")
            return None
        return Principal(user_id=user_id, email=email)
