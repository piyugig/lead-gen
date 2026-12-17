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

Scraped text is untrusted, so both formats sanitise it:

* **XLSX** -- control characters openpyxl refuses (``\x00``-``\x1f`` bar tab/LF/CR)
  are removed, or one odd business name would fail the whole export; and a value
  starting with ``=`` is stored as plain text, never as a live formula.
* **CSV** -- a free-text value starting with ``= + - @`` (or tab/CR) is prefixed
  with ``'`` so a spreadsheet opening the file shows it rather than evaluating it
  (CSV/formula injection). Emails included; only the E.164 phone is left as-is.
"""

from __future__ import annotations

import csv
import io
import re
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

# 1-based column numbers of `_TEXT_COLUMNS`, for the XLSX writer.
_TEXT_COLUMN_INDEXES: frozenset[int] = frozenset(_HEADER.index(name) + 1 for name in _TEXT_COLUMNS)

# A leading character a spreadsheet would read as the start of a formula.
_FORMULA_TRIGGERS: tuple[str, ...] = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(value: str) -> str:
    """Neutralise a free-text value a spreadsheet would otherwise evaluate."""
    return f"'{value}" if value.startswith(_FORMULA_TRIGGERS) else value


# Code points XML 1.0 cannot carry: C0 controls other than tab/LF/CR, lone
# surrogates (they cannot be encoded as UTF-8 at all) and the noncharacters
# U+FFFE/U+FFFF. openpyxl's own ILLEGAL_CHARACTERS_RE covers only the controls,
# so the last two would still produce a workbook Excel refuses to open.
_XML_ILLEGAL_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _xlsx_safe(value: object) -> object:
    """Strip the characters an XLSX (XML) cell cannot hold from a string value."""
    return _XML_ILLEGAL_RE.sub("", value) if isinstance(value, str) else value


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
        for column, title in enumerate(_HEADER, start=1):
            sheet.cell(row=1, column=column, value=title)
        # Cells are set by explicit row/column, never through sheet.max_row or
        # sheet[n]: both scan every cell, which made the export quadratic.
        for row, lead in enumerate(leads, start=2):
            for column, value in enumerate(_cell_row(lead), start=1):
                cell = sheet.cell(row=row, column=column, value=_xlsx_safe(value))
                # openpyxl turns any string starting with "=" into a formula, and
                # one like "#N/A" into an error cell that breaks formulas over the
                # row; a scraped value must stay inert text.
                if cell.data_type in ("f", "e"):
                    cell.data_type = "s"
                if column in _TEXT_COLUMN_INDEXES:
                    cell.number_format = "@"

        buffer = io.BytesIO()
        workbook.save(buffer)
        return buffer.getvalue()


def _string_row(lead: Lead) -> list[str]:
    """Every field as a string -- the CSV shape, free text formula-neutralised."""
    primary = lead.primary_email
    return [
        _csv_safe(lead.name),
        _csv_safe(lead.category or ""),
        lead.phone.e164 if lead.phone else "",
        # Emails are neutralised too: a mailto-derived address only has to match a
        # loose shape, so it can start with "=". The E.164 phone cannot ("+" and
        # digits only) and is left as-is so it is not shown with a stray quote.
        _csv_safe(primary.value) if primary else "",
        _csv_safe(";".join(email.value for email in lead.emails)),
        _csv_safe(lead.website.url) if lead.website else "",
        *(_csv_safe(lead.socials.get(platform, "")) for platform in SOCIAL_PLATFORMS),
        _csv_safe(lead.address or ""),
        _csv_safe(lead.city or ""),
        _csv_safe(lead.state or ""),
        _csv_safe(lead.postal_code or ""),
        _csv_safe(lead.country or ""),
        str(lead.rating) if lead.rating is not None else "",
        str(lead.reviews_count) if lead.reviews_count is not None else "",
        lead.source.value,
        _csv_safe(lead.source_ref or ""),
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
