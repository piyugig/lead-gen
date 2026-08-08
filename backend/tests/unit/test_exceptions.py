"""Tests for the exception hierarchy.

The wire contract matters most: the Chrome extension branches on `error.code`,
so a code that silently changes shape is a broken client. These tests pin it.
"""

from __future__ import annotations

import pytest

from app.core.exceptions import (
    AppError,
    BlockedByTargetError,
    CaptchaDetectedError,
    ConfigurationError,
    DuplicateLeadError,
    ErrorCode,
    JobNotFoundError,
    NoResultsError,
    NotFoundError,
    OperationTimeoutError,
    ParseError,
    ScraperError,
    ValidationError,
)

pytestmark = pytest.mark.unit


class TestAppError:
    def test_the_default_message_is_used_when_none_is_given(self) -> None:
        error = ValidationError()

        assert error.message == ValidationError.default_message
        assert str(error) == ValidationError.default_message

    def test_an_explicit_message_wins(self) -> None:
        error = ValidationError("Category must not be empty.")

        assert error.message == "Category must not be empty."

    def test_details_are_carried(self) -> None:
        error = NotFoundError("No such job.", details={"job_id": "abc123"})

        assert error.details == {"job_id": "abc123"}

    def test_the_cause_is_chained(self) -> None:
        root = ValueError("boom")
        error = ConfigurationError("Bad config.", cause=root)

        assert error.cause is root
        assert error.__cause__ is root

    def test_serialisation_matches_the_wire_contract(self) -> None:
        error = CaptchaDetectedError(details={"provider": "google_maps", "scraped": 46})

        assert error.to_dict() == {
            "code": "CAPTCHA_DETECTED",
            "message": CaptchaDetectedError.default_message,
            "retryable": False,
            "details": {"provider": "google_maps", "scraped": 46},
        }

    def test_empty_details_are_omitted_from_the_payload(self) -> None:
        assert "details" not in ValidationError().to_dict()


class TestStatusMapping:
    @pytest.mark.parametrize(
        ("error", "expected_status", "expected_code"),
        [
            (ValidationError(), 422, ErrorCode.VALIDATION_ERROR),
            (NotFoundError(), 404, ErrorCode.NOT_FOUND),
            (JobNotFoundError(), 404, ErrorCode.JOB_NOT_FOUND),
            (DuplicateLeadError(), 409, ErrorCode.DUPLICATE_LEAD),
            (NoResultsError(), 404, ErrorCode.NO_RESULTS),
            (OperationTimeoutError(), 504, ErrorCode.TIMEOUT),
            (ScraperError(), 502, ErrorCode.SCRAPER_ERROR),
            (CaptchaDetectedError(), 503, ErrorCode.CAPTCHA_DETECTED),
            (BlockedByTargetError(), 503, ErrorCode.BLOCKED_BY_TARGET),
            (ConfigurationError(), 500, ErrorCode.CONFIGURATION_ERROR),
        ],
    )
    def test_each_error_maps_to_its_status_and_code(
        self, error: AppError, expected_status: int, expected_code: ErrorCode
    ) -> None:
        assert error.http_status == expected_status
        assert error.code is expected_code


class TestRetryability:
    """The retry policy in Step 3 reads this flag; getting it wrong means either
    hammering a site that has already blocked us, or giving up on a blip."""

    @pytest.mark.parametrize(
        "error",
        [OperationTimeoutError(), ScraperError(), CaptchaDetectedError(), ParseError()],
    )
    def test_retryable_is_declared_deliberately(self, error: AppError) -> None:
        assert isinstance(error.retryable, bool)

    def test_a_timeout_is_worth_retrying(self) -> None:
        assert OperationTimeoutError().retryable is True

    def test_a_captcha_is_not_worth_retrying(self) -> None:
        # Retrying into a CAPTCHA only deepens the block.
        assert CaptchaDetectedError().retryable is False

    def test_a_parse_failure_is_not_worth_retrying(self) -> None:
        # The DOM will not change shape on the second attempt.
        assert ParseError().retryable is False

    def test_a_validation_failure_is_never_retryable(self) -> None:
        assert ValidationError().retryable is False


class TestHierarchy:
    def test_every_application_error_derives_from_app_error(self) -> None:
        for error_type in (ScraperError, ValidationError, JobNotFoundError, ParseError):
            assert issubclass(error_type, AppError)

    def test_scraper_errors_share_a_base(self) -> None:
        # Step 3's job runner catches ScraperError once, rather than enumerating
        # every provider failure mode.
        for error_type in (BlockedByTargetError, CaptchaDetectedError, ParseError):
            assert issubclass(error_type, ScraperError)

    def test_error_codes_are_unique(self) -> None:
        values = [code.value for code in ErrorCode]

        assert len(values) == len(set(values))
