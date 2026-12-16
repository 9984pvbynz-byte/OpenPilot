"""Bounded excerpts from complete UIA texts, indexed by original Unicode code points."""

from hashlib import sha256
from typing import Any

from .windows_uia import DesktopError

CHUNK_SIZE = 1024
MAX_QUOTE = 256
MAX_ANSWER = 512


def _digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def _changed() -> DesktopError:
    return DesktopError("TEXT_CHANGED", 409, "A document changed since it was read.")


def read_text(text: str, start: int, digest: str | None = None) -> dict[str, Any]:
    actual = _digest(text)
    if digest is not None and actual != digest:
        raise _changed()
    if type(start) is not int or not 0 <= start <= max(1, len(text)):
        raise DesktopError("TEXT_RANGE_INVALID", 422, "The requested position is outside the document.")
    offset = start - 1 if start else max(0, len(text) - CHUNK_SIZE)
    return {"length": len(text), "start": offset + 1, "text": text[offset:offset + CHUNK_SIZE], "digest": actual}


def quote_text(
    texts: list[str], sources: list[dict[str, Any]], source_index: int,
    quote_start: int, quote: str,
) -> dict[str, Any]:
    """Check every contributing document. Only the exact citation, never the model answer, is evidence."""
    if (not 1 <= len(sources) <= 2 or len(texts) != len(sources)
            or type(source_index) is not int or not 0 <= source_index < len(sources)):
        raise DesktopError("TEXT_RANGE_INVALID", 422, "The requested source is not available.")
    for text, item in zip(texts, sources, strict=True):
        if _digest(text) != item["digest"]:
            raise _changed()
    text = texts[source_index]
    if type(quote_start) is not int or not 1 <= quote_start <= len(text):
        raise DesktopError("TEXT_RANGE_INVALID", 422, "The citation position is outside the document.")
    if not 1 <= len(quote) <= MAX_QUOTE or not text.startswith(quote, quote_start - 1):
        raise DesktopError("TEXT_QUOTE_INVALID", 422, "The citation does not match the document at this position.")
    return {"title": sources[source_index]["source"]["title"], "length": len(text),
            "quote_start": quote_start, "quote": quote}
