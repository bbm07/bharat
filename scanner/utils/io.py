"""File I/O helpers.

Every read and write in this project goes through here so that
``encoding="utf-8"`` is applied without exception. Indian company names and
exchange headlines routinely contain characters (₹, curly quotes, en-dashes)
that crash the Windows cp1252 default codec.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Iterable, Sequence

ENCODING = "utf-8"


def read_text(path: str | Path) -> str:
    return Path(path).read_text(encoding=ENCODING)


def write_text(path: str | Path, text: str) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding=ENCODING)
    return p


def read_json(path: str | Path) -> Any:
    with Path(path).open("r", encoding=ENCODING) as fh:
        return json.load(fh)


def write_json(path: str | Path, obj: Any, indent: int = 2) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding=ENCODING) as fh:
        # ensure_ascii=False keeps ₹ and Devanagari readable in the artefact
        json.dump(obj, fh, indent=indent, ensure_ascii=False, default=str)
    return p


def write_csv(path: str | Path, rows: Iterable[dict[str, Any]], columns: Sequence[str]) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    # newline="" is required on Windows or csv writes \r\r\n
    with p.open("w", encoding=ENCODING, newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(columns), extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return p
