"""Formatting helpers for the Markdown pages: numbers, links, bullets and tables."""

import json
from enum import Enum
from math import floor, log10
from os import environ

WWW_URL = environ.get("WWW_BASE_URL", "https://sparecores.com").rstrip("/")
"""The sparecores.com pages that the Markdown pages copy and link to."""
KEEPER_URL = environ.get("KEEPER_BASE_URL", "https://keeper.sparecores.net").rstrip("/")
"""The public URL of this API, for links to the JSON endpoints."""

HOURS_PER_MONTH = 730


def page_url(*parts: str, md: bool = False) -> str:
    """URL of a sparecores.com page, e.g. `page_url("server", "aws", "m7g.large")`."""
    return WWW_URL + "/" + "/".join(parts) + (".md" if md else "")


def region_name(region) -> str:
    """The display name of a region, or its vendor's name for it when the display name
    has no city, e.g. `Mexico (Central)` instead of ` (MX)`."""
    name = (region.display_name or "").strip()
    return region.name if not name or name.startswith("(") else name


def link(text: str, url: str) -> str:
    return f"[{escape(text)}]({url})"


def number(value, digits: int = 3) -> str:
    """Round to significant digits, in exponent notation for very large or small values.

    >>> number(8420123456)
    '8.42e9'
    >>> number(1234.5)
    '1230'
    >>> number(0.00042)
    '4.2e-4'
    >>> number(0.012345, 4)
    '0.01235'
    >>> number(None)
    '-'
    """
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if value == 0:
        return "0"
    if abs(value) >= 1e6 or abs(value) < 1e-3:
        mantissa, exponent = f"{value:.{digits - 1}e}".split("e")
        if "." in mantissa:
            mantissa = mantissa.rstrip("0").rstrip(".")
        return f"{mantissa}e{int(exponent)}"
    rounded = round(value, digits - 1 - floor(log10(abs(value))))
    return f"{rounded:.15g}"


def quantity(value) -> str:
    """Capacities and other specs: 4 significant digits, but never rounds integers.

    >>> quantity(65536)
    '65536'
    >>> quantity(70866.0)
    '70866'
    >>> quantity(69.2051)
    '69.21'
    """
    if value is None:
        return "-"
    if value == 0:
        return "0"
    return f"{round(value, max(0, 3 - floor(log10(abs(value))))):.15g}"


def price(value) -> str:
    """Prices with 4 significant digits, never in exponent notation.

    >>> price(0.000123)
    '0.000123'
    >>> price(1234.567)
    '1235'
    """
    if value is None:
        return "-"
    if value == 0:
        return "0"
    rounded = round(value, 3 - floor(log10(abs(value))))
    return f"{rounded:.15g}" if abs(rounded) >= 1e-4 else f"{rounded:.10f}".rstrip("0")


def value(x) -> str:
    """Any field value as text: enums by their value, lists joined, dicts as JSON."""
    if x is None or x == [] or x == "":
        return "-"
    if isinstance(x, bool):
        return "yes" if x else "no"
    if isinstance(x, Enum):
        return str(x.value)
    if isinstance(x, float):
        return quantity(x)
    if isinstance(x, (list, tuple)):
        return ", ".join(value(i) for i in x)
    if isinstance(x, dict):
        return json.dumps(x, default=str)
    if hasattr(x, "model_dump"):
        return value(x.model_dump())
    return str(x)


def product_name(*parts) -> str:
    """The manufacturer, family and model of a CPU or accelerator, without repeating the
    manufacturer or the previous part.

    >>> product_name("Ampere", "Ampere Altra", "Neoverse-N1")
    'Ampere Altra Neoverse-N1'
    >>> product_name("AMD", "EPYC", None)
    'AMD EPYC'
    >>> product_name("NVIDIA", "Ampere", "NVIDIA A10G")
    'NVIDIA Ampere A10G'
    """
    names = []
    for part in (p.strip() for p in parts if p):
        if names:
            part = part.removeprefix(names[0] + " ")
        if names and part.lower().startswith(names[-1].lower()):
            names.pop()
        names.append(part)
    return " ".join(names)


def escape(text: str) -> str:
    """Make text safe in a table cell or a single line: no pipes or line breaks."""
    return " ".join(str(text).split()).replace("|", "\\|")


def front_matter(fields: dict) -> str:
    """YAML front matter, with JSON strings (valid YAML) to be safe with any value."""
    lines = ["---"]
    for key, val in fields.items():
        if isinstance(val, Enum):
            val = val.value
        lines.append(f"{key}: {json.dumps(val if val is None else str(val))}")
    lines.append("---")
    return "\n".join(lines)


def bullets(items) -> str:
    """`- key: value` lines from (key, value) pairs; pairs without a value are left out."""
    return "\n".join(
        f"- {key}: {val}" for key, val in items if val not in (None, "", "-")
    )


def _is_number(cell: str) -> bool:
    if cell == "-":
        return True
    try:
        float(cell.replace(",", ""))
        return True
    except ValueError:
        return False


MAX_WIDTH = 50
"""The widest column padded to align its cells."""


def table(header: list[str], rows: list[list[str]]) -> str:
    """A Markdown table with the columns aligned, numeric columns to the right."""
    header = [escape(h) for h in header]
    rows = [[escape(c) for c in row] for row in rows]
    # a long cell overflows instead of padding its whole column
    widths = [
        min(max([len(header[i])] + [len(row[i]) for row in rows] + [3]), MAX_WIDTH)
        for i in range(len(header))
    ]
    numeric = [
        any(row[i] != "-" for row in rows) and all(_is_number(row[i]) for row in rows)
        for i in range(len(header))
    ]

    def line(cells):
        padded = [
            cell.rjust(widths[i]) if numeric[i] else cell.ljust(widths[i])
            for i, cell in enumerate(cells)
        ]
        return "| " + " | ".join(padded) + " |"

    separator = "| " + " | ".join(
        "-" * (width - 1) + ":" if numeric[i] else "-" * width
        for i, width in enumerate(widths)
    )
    return "\n".join([line(header), separator + " |"] + [line(row) for row in rows])


def join(*blocks) -> str:
    """Join non-empty blocks of Markdown with blank lines."""
    return "\n\n".join(block for block in blocks if block)
