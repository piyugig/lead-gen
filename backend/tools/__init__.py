"""Operator tools that drive the application's public interfaces.

Not part of the app or its layers -- these are standalone utilities (validation,
diagnostics) that *use* `app.*` the way an external caller would, and never change
its architecture. See `docs/VALIDATION-PLAN.md`.
"""
