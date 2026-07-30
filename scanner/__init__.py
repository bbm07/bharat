"""Indian Equity Value-Event Scanner.

Layer 1 (ingestion) is implemented. Layers 2-6 (classifier, materiality scoring,
watchlist matching, output, event-study validation) are not built yet.
"""

from .models import Announcement, SCHEMA_VERSION

__version__ = "0.1.0"
__all__ = ["Announcement", "SCHEMA_VERSION", "__version__"]
