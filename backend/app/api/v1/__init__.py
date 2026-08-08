"""Version 1 of the HTTP API.

Versioning from the first endpoint, not retrofitted later. The Chrome extension
is an independently-deployed client that users may not update in lockstep with
the backend; a versioned prefix is what lets us change the contract without
bricking an installed extension.
"""
