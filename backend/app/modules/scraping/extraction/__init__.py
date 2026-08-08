"""Shared, provider-agnostic extraction building blocks (Step 3b-ii).

`FieldSpec`/`FieldMap` are the declarative selector vocabulary a provider's
`selectors.py` is written in; `extract_records` turns a rendered HTML snapshot
plus a field map into plain record dicts; `normalize` turns those raw strings
into clean values via named, provider-agnostic transforms. The provider parsers
are layered on top of these three, and reuse them unchanged.
"""

from app.modules.scraping.extraction.field_map import TEXT, FieldMap, FieldSpec
from app.modules.scraping.extraction.html_extractor import (
    element_attribute,
    element_present,
    extract_records,
)
from app.modules.scraping.extraction.normalize import (
    TRANSFORM_NAMES,
    NormalizationContext,
    UnknownTransformError,
    apply_field_transforms,
    normalize_value,
    validate_transforms,
)

__all__ = [
    "TEXT",
    "TRANSFORM_NAMES",
    "FieldMap",
    "FieldSpec",
    "NormalizationContext",
    "UnknownTransformError",
    "apply_field_transforms",
    "element_attribute",
    "element_present",
    "extract_records",
    "normalize_value",
    "validate_transforms",
]
