"""The lead exporter -- the concrete `ExporterPort`.

Renders a search's leads to CSV (stdlib `csv`) or XLSX (openpyxl). Both share one
header and the same field order, so the two formats never drift.

The XLSX path writes phone, pincode and source_ref as **text** cells: a phone like
``+911412345678`` is a numeric-looking string that Excel, left to itself, reformats
into scientific notation (``9.19E+11``). Forcing those columns to text is why the
spreadsheet -- not the CSV -- is the download meant to be opened in Excel. Rating
and review count stay real numbers so they sort and filter numerically.

openpyxl ships no type stubs; it is wrapped entirely behind `to_xlsx(...) -> bytes`
here, so its untyped internals never leak into the typed codebase.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Sequence

from openpyxl import Workbook

from app.domain.entities import Lead
from app.domain.ports.exporter import ExporterPort
from app.domain.social import SOCIAL_PLATFORMS

_HEADER: tuple[str, ...] = (
    "name",
    "category",
    "phone",
    "email",
    "all_emails",
    "website",
    *SOCIAL_PLATFORMS,  # instagram, whatsapp, linkedin, facebook, twitter, youtube
    "address",
    "city",
    "state",
    "postal_code",
    "country",
    "rating",
    "reviews_count",
    "source",
    "source_ref",
    "status",
)

# Digit-string columns Excel would otherwise coerce to a number; kept as text.
_TEXT_COLUMNS: tuple[str, ...] = ("phone", "postal_code", "source_ref")


class LeadExporter(ExporterPort):
    """Renders leads to a CSV or an XLSX document."""

    def to_csv(self, leads: Sequence[Lead]) -> str:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(_HEADER)
        for lead in leads:
            writer.writerow(_string_row(lead))
        return buffer.getvalue()

    def to_xlsx(self, leads: Sequence[Lead]) -> bytes:
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Leads"
        sheet.append(list(_HEADER))
        for lead in leads:
            sheet.append(_cell_row(lead))
        _force_text_columns(sheet)

        buffer = io.BytesIO()
        workbook.save(buffer)
        return buffer.getvalue()


def _string_row(lead: Lead) -> list[str]:
    """Every field as a string -- the CSV shape."""
    primary = lead.primary_email
    return [
        lead.name,
        lead.category or "",
        lead.phone.e164 if lead.phone else "",
        primary.value if primary else "",
        ";".join(email.value for email in lead.emails),
        lead.website.url if lead.website else "",
        *(lead.socials.get(platform, "") for platform in SOCIAL_PLATFORMS),
        lead.address or "",
        lead.city or "",
        lead.state or "",
        lead.postal_code or "",
        lead.country or "",
        str(lead.rating) if lead.rating is not None else "",
        str(lead.reviews_count) if lead.reviews_count is not None else "",
        lead.source.value,
        lead.source_ref or "",
        lead.status.value,
    ]


def _cell_row(lead: Lead) -> list[object]:
    """The XLSX shape: rating/reviews stay numeric, empty numbers become blank."""
    primary = lead.primary_email
    return [
        lead.name,
        lead.category or "",
        lead.phone.e164 if lead.phone else "",
        primary.value if primary else "",
        ";".join(email.value for email in lead.emails),
        lead.website.url if lead.website else "",
        *(lead.socials.get(platform, "") for platform in SOCIAL_PLATFORMS),
        lead.address or "",
        lead.city or "",
        lead.state or "",
        lead.postal_code or "",
        lead.country or "",
        lead.rating if lead.rating is not None else None,
        lead.reviews_count if lead.reviews_count is not None else None,
        lead.source.value,
        lead.source_ref or "",
        lead.status.value,
    ]


def _force_text_columns(sheet: object) -> None:
    """Mark the phone/pincode/source_ref data cells as text so Excel keeps them."""
    for name in _TEXT_COLUMNS:
        column = _HEADER.index(name) + 1
        for row in range(2, sheet.max_row + 1):  # type: ignore[attr-defined]
            sheet.cell(row=row, column=column).number_format = "@"  # type: ignore[attr-defined]
