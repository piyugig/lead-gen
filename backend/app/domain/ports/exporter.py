"""The exporter port -- render leads into a downloadable document.

A search's leads are handed to the client as a file (CSV in Phase 1). Keeping the
rendering behind a port means the endpoint depends on the capability, not the
format, so a future XLSX or JSON exporter is a new adapter and nothing else.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence

from app.domain.entities import Lead


class ExporterPort(ABC):
    """Renders leads into an exportable document."""

    @abstractmethod
    def to_csv(self, leads: Sequence[Lead]) -> str:
        """Render `leads` as a CSV document, including a header row."""

    @abstractmethod
    def to_xlsx(self, leads: Sequence[Lead]) -> bytes:
        """Render `leads` as an XLSX workbook (raw bytes), including a header row.

        Numeric-looking identifiers -- phone, pincode -- are written as *text*
        cells, so a spreadsheet shows a phone verbatim (`+911412345678`) instead of
        mangling it into scientific notation. This is the reason a spreadsheet, not
        a CSV, is the download users open in Excel.
        """
