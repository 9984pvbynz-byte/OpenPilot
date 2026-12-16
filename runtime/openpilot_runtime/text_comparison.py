"""Exact, bounded UIA text evidence. Never return whole documents to the planner."""

from hashlib import sha256

MAX_TEXT = 65_536
CONTEXT = 24


def compare_texts(left_title: str, left: str, right_title: str, right: str) -> dict:
    # Positions refer to original Unicode code points; no trimming or normalization.
    offset = 0
    while offset < min(len(left), len(right)) and left[offset] == right[offset]:
        offset += 1
    equal = left == right
    if len(left) == len(right):
        single = not equal and left[offset + 1:] == right[offset + 1:]
    else:
        shorter, longer = sorted((left, right), key=len)
        single = len(longer) == len(shorter) + 1 and shorter[offset:] == longer[offset + 1:]
    start = max(0, offset - CONTEXT)

    def excerpt(title, text):
        return {"title": title, "length": len(text), "quote_start": start + 1,
                "quote": text[start:offset + CONTEXT + 1]}

    return {
        "equal": equal, "first_difference": None if equal else offset + 1, "single_change": single,
        "left": excerpt(left_title, left), "right": excerpt(right_title, right),
        "digests": [sha256(text.encode("utf-8")).hexdigest() for text in (left, right)],
    }
