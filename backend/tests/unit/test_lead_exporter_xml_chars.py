"""P4: XML-illegal code points in scraped text never break the XLSX export."""

from __future__ import annotations

import io

import pytest
from openpyxl import load_workbook

from app.domain.entities import Lead
from app.domain.enums import SourceType
from app.domain.value_objects import Fingerprint
from app.infrastructure.export import LeadExporter

pytestmark = pytest.mark.unit


def _lead(name: str) -> Lead:
    return Lead(
        fingerprint=Fingerprint.of("google_maps", "r1"),
        source=SourceType.GOOGLE_MAPS,
        source_ref="r1",
        name=name,
    )


@pytest.mark.parametrize(
    "dirty",
    [
        "Acme￾Dental",  # noncharacter U+FFFE
        "Acme￿Dental",  # noncharacter U+FFFF
        "Acme\ud800Dental",  # a lone surrogate (cannot be UTF-8 encoded)
        "Acme\x00\x0bDental\x1f",  # C0 controls (already handled before)
    ],
)
def test_xlsx_strips_xml_illegal_code_points(dirty: str) -> None:
    data = LeadExporter().to_xlsx([_lead(dirty)])

    sheet = load_workbook(io.BytesIO(data)).active
    header = [cell.value for cell in sheet[1]]
    assert sheet.cell(row=2, column=header.index("name") + 1).value == "AcmeDental"


def test_xlsx_keeps_legal_text_untouched() -> None:
    text = "Café\tदंत चिकित्सा 🦷"
    data = LeadExporter().to_xlsx([_lead(text)])

    sheet = load_workbook(io.BytesIO(data)).active
    header = [cell.value for cell in sheet[1]]
    assert sheet.cell(row=2, column=header.index("name") + 1).value == text
