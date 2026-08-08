"""Lead Generator backend.

A local-first lead scraping service built on a hexagonal (ports & adapters)
architecture. See docs/ARCHITECTURE.md for the full design.
"""

__all__ = ["__version__"]

# The authoritative version lives in config/default.yaml (app.version) and is
# surfaced through Settings. This constant exists only so that packaging tools
# and `python -c "import app; print(app.__version__)"` have something to read.
__version__ = "0.1.0"
