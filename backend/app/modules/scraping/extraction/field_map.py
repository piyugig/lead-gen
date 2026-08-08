"""The field-map vocabulary shared by every provider's parser.

A `FieldSpec` describes how to read one target field from a result "card": an
ordered list of candidate CSS selectors (primary first, fallbacks after), what to
read off the matched element (its text or a named attribute), and an optional
*named* normalization to apply later. A `FieldMap` is the ordered set of those
specs for a provider.

The design point is that this module is **pure data structures, no logic** and,
crucially, no provider knowledge: `providers/<name>/selectors.py` builds a
`FieldMap` out of `FieldSpec`s, and the generic `html_extractor` consumes it. A
site markup change is therefore an edit to selector *data*, never to extraction
code. The normalization is stored as a *name* (a string), not a function, so the
whole structure stays declarative and trivially inspectable.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

# The sentinel `attribute` value meaning "read the element's text content"
# rather than one of its HTML attributes.
TEXT: str = "text"


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """How to extract one field from a result card.

    Attributes:
        field: The name of the field produced, e.g. ``"name"`` or ``"raw_phone"``.
            Becomes the key in the extracted record dict.
        selectors: Candidate CSS selectors, **most-preferred first**. The
            extractor tries each in turn until one matches and yields a value;
            list order *is* the selector priority.
        attribute: What to read from the matched element -- ``TEXT`` for its text
            content, or an attribute name such as ``"href"`` or ``"aria-label"``.
        transform: An optional *name* of a normalization to apply downstream
            (e.g. ``"digits"``, ``"absolute_url"``). Resolved by `normalize.py`;
            kept as a string here so the field map stays pure data.
    """

    field: str
    selectors: tuple[str, ...]
    attribute: str = TEXT
    transform: str | None = None

    def __post_init__(self) -> None:
        if not self.field.strip():
            raise ValueError("FieldSpec.field must not be blank.")
        if not self.selectors:
            raise ValueError(f"FieldSpec {self.field!r} needs at least one selector.")
        if any(not selector.strip() for selector in self.selectors):
            raise ValueError(f"FieldSpec {self.field!r} has a blank selector.")
        if not self.attribute.strip():
            raise ValueError(f"FieldSpec {self.field!r} has a blank attribute.")


@dataclass(frozen=True, slots=True)
class FieldMap:
    """An ordered collection of `FieldSpec`s for one provider's result card."""

    fields: tuple[FieldSpec, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.fields:
            raise ValueError("A FieldMap must define at least one field.")
        names = [spec.field for spec in self.fields]
        duplicates = {name for name in names if names.count(name) > 1}
        if duplicates:
            raise ValueError(f"Duplicate field name(s) in FieldMap: {sorted(duplicates)}.")

    def __iter__(self) -> Iterator[FieldSpec]:
        return iter(self.fields)

    def __len__(self) -> int:
        return len(self.fields)

    @property
    def field_names(self) -> tuple[str, ...]:
        """The field names this map produces, in order."""
        return tuple(spec.field for spec in self.fields)
