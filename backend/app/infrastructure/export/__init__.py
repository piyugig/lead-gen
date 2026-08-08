"""Exporter adapters.

Exposes `LeadExporter`, the `ExporterPort` behind the search export endpoint. It
renders a job's leads to CSV or XLSX; the endpoint serves the XLSX so phone and
pincode columns survive being opened in Excel.
"""

from app.infrastructure.export.lead_exporter import LeadExporter

__all__ = ["LeadExporter"]
