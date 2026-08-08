"""Canonical social / contact platform keys (Milestone 4).

The vocabulary of ``Lead.socials``: the platforms the enricher harvests and the
export/API expose, in display order. It lives in the domain because it is part of
the lead contract, and is shared by the extractor (which fills the map), the
exporter and the API schema (which read it) -- so adding a platform is a one-line
change here, kept in sync everywhere.
"""

from __future__ import annotations

INSTAGRAM = "instagram"
WHATSAPP = "whatsapp"
LINKEDIN = "linkedin"
FACEBOOK = "facebook"
TWITTER = "twitter"
YOUTUBE = "youtube"

# Display / column order for the export and the extension.
SOCIAL_PLATFORMS: tuple[str, ...] = (
    INSTAGRAM,
    WHATSAPP,
    LINKEDIN,
    FACEBOOK,
    TWITTER,
    YOUTUBE,
)
