"""The domain layer: entities, enumerations, value objects and ports.

This package must import **nothing** outside the Python standard library. No
FastAPI, no SQLAlchemy, no Playwright, no Pydantic. That constraint is what
makes the business rules testable in isolation and the infrastructure
replaceable -- and it is checked by the import-boundary test in
`tests/unit/test_architecture.py`.
"""
