"""Bounded, deterministic transformations over literal task arguments."""

import csv
from decimal import Decimal
from hashlib import sha256
from io import StringIO
import json
import math

from .catalog import _unique


def csv_text(rows):
    stream = StringIO(newline="")
    csv.writer(stream, lineterminator="\r\n").writerows(rows)
    return stream.getvalue()


def csv_rows(text):
    rows = list(csv.reader(StringIO(text, newline=""), strict=True))
    if not rows or not rows[0] or any(len(row) != len(rows[0]) for row in rows):
        raise ValueError("Expected a rectangular CSV table.")
    return rows


def _json(text, *, exact=False):
    def number(value):
        parsed = float(value)
        if not math.isfinite(parsed) or Decimal(str(parsed)) != Decimal(value):
            raise ValueError("Unsupported JSON number.")
        return parsed

    def invalid(value):
        raise ValueError("Non-finite JSON number.")

    value = json.loads(text, object_pairs_hook=_unique, parse_constant=invalid,
                       parse_float=Decimal if exact else number, parse_int=Decimal if exact else int)
    pending = [(value, 0)]
    while pending:
        item, depth = pending.pop()
        if depth > 32:
            raise ValueError("JSON nesting exceeds the conversion budget.")
        if isinstance(item, (dict, list)):
            children = item.values() if isinstance(item, dict) else item
            pending.extend((child, depth + 1) for child in children)
    return value


def _equal(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_equal(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_equal(a, b) for a, b in zip(left, right))
    return left == right


def compute(tool, args):
    text = args.get("text", "")
    if tool == "verify.text":
        return {"matches": args["actual"] == args["expected"]}
    if tool == "verify.contains":
        return {"matches": args["query"] in text}
    if tool == "verify.json":
        return {"matches": _equal(_json(args["actual"], exact=True), _json(args["expected"], exact=True))}
    if tool == "verify.csv-headers":
        return {"matches": [csv_rows(args["csv"])[0]] == csv_rows(args["expected"])}
    if tool == "data.text.stats":
        return {"characters": len(text), "lines": len(text.splitlines()), "bytes": len(text.encode())}
    if tool == "data.text.sha256":
        return {"sha256": sha256(text.encode()).hexdigest()}
    if tool == "data.text.sort":
        return {"text": "\n".join(sorted(text.splitlines()))}
    if tool == "data.text.deduplicate":
        return {"text": "\n".join(dict.fromkeys(text.splitlines()))}
    if tool == "data.json.format":
        return {"text": json.dumps(_json(text), ensure_ascii=False, indent=2)}
    if tool == "data.json.minify":
        return {"text": json.dumps(_json(text), ensure_ascii=False, separators=(",", ":"))}
    if tool == "data.csv.to-json":
        headers, *rows = csv_rows(text)
        if not all(headers) or len(set(headers)) != len(headers):
            raise ValueError("Expected unique column names.")
        records = [dict(zip(headers, row)) for row in rows]
        return {"text": json.dumps(records, ensure_ascii=False)}
    if tool == "data.json.to-csv":
        rows = _json(text)
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict) or not rows[0]:
            raise ValueError("Expected a list of records.")
        headers = rows[0].keys()
        if any(not isinstance(row, dict) or row.keys() != headers or
               any(isinstance(v, (list, dict)) for v in row.values()) for row in rows):
            raise ValueError("Expected matching flat records.")
        return {"text": csv_text([headers, *([row[key] for key in headers] for row in rows)])}
    raise ValueError("Unsupported conversion.")
