"""Layer 5: output — markdown report plus JSON/CSV feed."""

from .feed import FEED_COLUMNS, build_manifest, flat_rows, write_feed
from .markdown import build_markdown

__all__ = ["FEED_COLUMNS", "build_manifest", "build_markdown", "flat_rows", "write_feed"]
