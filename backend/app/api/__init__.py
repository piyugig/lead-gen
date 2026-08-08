"""The HTTP layer.

Its entire job is translation: HTTP request -> DTO -> service call -> DTO ->
HTTP response, plus turning an `AppError` into a status code. It holds no
business logic. If a rule about *leads* ever appears in this package, it is in
the wrong place.
"""
