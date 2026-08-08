"""Small, dependency-free utilities shared across modules.

The bar for adding something here is deliberately high: a helper belongs in the
module that uses it until a *second* module genuinely needs it. A `common`
package that becomes a dumping ground is how a codebase acquires a circular
dependency graph.

Populated from Step 3 onwards: retry policies, the token-bucket rate limiter,
and text normalisation helpers.
"""
