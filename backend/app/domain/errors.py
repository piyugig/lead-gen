"""Domain errors.

The domain layer is plain Python -- it may not import `app.core.exceptions`,
because `test_architecture.py` forbids the innermost layer from depending on any
other application layer (see `TestDomainPurity`). So the domain raises its own
errors here, and they subclass the builtin `ValueError`: a construction that
violates a domain rule *is* a bad value.

At the HTTP boundary (Step 5) these are caught and translated into the
application's `ValidationError`, which carries the stable `VALIDATION_ERROR`
code the Chrome extension branches on. Keeping the two hierarchies separate is
what lets the domain stay framework-free while the API stays wire-compatible.
"""

from __future__ import annotations


class DomainError(ValueError):
    """Base class for every violated domain invariant.

    Subclasses `ValueError` so that callers who only care that *some* value was
    rejected can catch the builtin, while callers that need the specific reason
    can catch the precise subclass.
    """


class InvalidValueError(DomainError):
    """A value object rejected the input it was asked to represent.

    `subject` names the kind of value in the message, so a stray phone string
    reads as ``Invalid phone number: '...'`` rather than a generic failure.
    """

    subject: str = "value"

    def __init__(self, value: object, *, reason: str | None = None) -> None:
        self.value = value
        self.reason = reason
        suffix = f" ({reason})" if reason else ""
        super().__init__(f"Invalid {self.subject}: {value!r}{suffix}")


class InvalidPhoneNumberError(InvalidValueError):
    """The string could not be normalised into an E.164 phone number."""

    subject = "phone number"


class InvalidEmailError(InvalidValueError):
    """The string is not a syntactically valid email address."""

    subject = "email address"


class InvalidWebsiteError(InvalidValueError):
    """The string is not a usable http(s) website URL."""

    subject = "website"


class InvalidFingerprintError(InvalidValueError):
    """The value is not a valid deduplication fingerprint."""

    subject = "fingerprint"


class InvalidLeadError(InvalidValueError):
    """A `Lead` was constructed in a state that breaks its invariants."""

    subject = "lead"


class InvalidSearchQueryError(InvalidValueError):
    """A `SearchQuery` is missing a category, a location, or a result budget."""

    subject = "search query"


class IllegalJobTransitionError(DomainError):
    """A `SearchJob` was asked to make a state transition its status forbids.

    Example: completing a job that is still `PENDING`, or cancelling one that has
    already `FAILED`. The job's lifecycle is a small state machine, and this is
    the guard rail that keeps a race in the job runner from corrupting it.
    """

    def __init__(self, *, current: object, action: str) -> None:
        self.current = current
        self.action = action
        super().__init__(f"Cannot {action} a job in state {current!r}.")
