"""Mint a development bearer token for the mock auth validator (Milestone 6, P2).

Signs an HS256 JWT with the configured ``auth.mock_secret`` so the authenticated API
and the extension login can be exercised before NQD's OAuth is wired. **Development
only** -- this token is trusted only while ``auth.mode='mock'``.

    PYTHONPATH=backend python scripts/mint_dev_token.py --email you@example.com
    PYTHONPATH=backend python scripts/mint_dev_token.py --email you@example.com --hours 24
"""

from __future__ import annotations

import argparse
import datetime as dt

import jwt

from app.core.config import get_settings


def main() -> int:
    parser = argparse.ArgumentParser(description="Mint a development HS256 bearer token.")
    parser.add_argument("--email", required=True, help="The user's email (email claim).")
    parser.add_argument("--user-id", default=None, help="Token subject; defaults to the email.")
    parser.add_argument("--hours", type=float, default=12.0, help="Token lifetime in hours.")
    parser.add_argument("--secret", default=None, help="Override auth.mock_secret.")
    args = parser.parse_args()

    secret = args.secret or get_settings().auth.mock_secret
    now = dt.datetime.now(tz=dt.UTC)
    claims = {
        "sub": args.user_id or args.email,
        "email": args.email,
        "iat": int(now.timestamp()),
        "exp": int((now + dt.timedelta(hours=args.hours)).timestamp()),
    }
    print(jwt.encode(claims, secret, algorithm="HS256"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
