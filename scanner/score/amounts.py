"""Extract numbers from filing text: money, percentages, rating notches.

Everything monetary is normalised to **INR crore**, the unit Indian equity
analysis actually uses. Filings are wildly inconsistent -- "Rs. 4,250 Crore",
"₹4250 cr", "INR 1.2 lakh crore", "Rs. 500 million", "USD 50 million" all
appear -- so the parser handles a scale table rather than one format.

Foreign currency is parsed but **not converted** unless an explicit FX rate is
supplied. Guessing USD/INR to manufacture a magnitude would be inventing the
number that the whole scoring layer rests on; an unconverted amount is reported
as unusable instead.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Multipliers into crore (1 crore = 1e7).
_SCALE_TO_CRORE: dict[str, float] = {
    "crore": 1.0,
    "crores": 1.0,
    "cr": 1.0,
    "lakh crore": 1e5,
    "lakh crores": 1e5,
    "lac crore": 1e5,
    "lakh": 0.01,
    "lakhs": 0.01,
    "lac": 0.01,
    "lacs": 0.01,
    "million": 0.1,
    "mn": 0.1,
    "billion": 100.0,
    "bn": 100.0,
    "trillion": 100000.0,
    "thousand": 1e-4,
}

# Longest first so "lakh crore" wins over "lakh".
_SCALE_ALTERNATION = "|".join(
    re.escape(unit) for unit in sorted(_SCALE_TO_CRORE, key=len, reverse=True)
)

_CURRENCY_TOKENS: dict[str, str] = {
    "₹": "INR",
    "rs": "INR",
    "rs.": "INR",
    "inr": "INR",
    "rupees": "INR",
    "$": "USD",
    "us$": "USD",
    "usd": "USD",
    "eur": "EUR",
    "€": "EUR",
    "gbp": "GBP",
    "£": "GBP",
}

_CURRENCY_ALTERNATION = "|".join(
    re.escape(token) for token in sorted(_CURRENCY_TOKENS, key=len, reverse=True)
)

_AMOUNT_RE = re.compile(
    rf"(?P<currency>{_CURRENCY_ALTERNATION})?\s*"
    rf"(?P<number>\d[\d,]*(?:\.\d+)?)\s*"
    rf"(?P<scale>{_SCALE_ALTERNATION})\b",
    re.IGNORECASE,
)

_PERCENT_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*(?:%|per\s*cent|percent)", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Amount:
    """A monetary figure found in text, normalised to crore where possible."""

    value_crore: float | None  # None when the currency could not be converted
    currency: str
    raw: str
    original_value: float
    scale: str

    @property
    def is_usable(self) -> bool:
        """False for a foreign-currency figure we refused to guess an FX rate for."""
        return self.value_crore is not None


def parse_amounts(text: str, usd_inr: float | None = None, fx: dict[str, float] | None = None) -> list[Amount]:
    """Find every monetary figure in ``text``.

    ``fx`` maps a currency code to its INR rate (e.g. ``{"USD": 83.5}``); the
    ``usd_inr`` shorthand is equivalent to ``{"USD": rate}``. Without a rate for
    a foreign currency, the amount comes back with ``value_crore=None`` rather
    than silently treated as rupees -- a 50-million-dollar deal read as ₹50 mn
    would understate the magnitude by ~83x.
    """
    rates = dict(fx or {})
    if usd_inr is not None:
        rates.setdefault("USD", usd_inr)
    rates["INR"] = 1.0

    found: list[Amount] = []
    for match in _AMOUNT_RE.finditer(text or ""):
        token = (match.group("currency") or "").strip().lower()
        # An unprefixed figure in an Indian filing is rupees.
        currency = _CURRENCY_TOKENS.get(token, "INR")
        try:
            number = float(match.group("number").replace(",", ""))
        except ValueError:  # pragma: no cover - regex guarantees a number
            continue
        scale = match.group("scale").lower()
        multiplier = _SCALE_TO_CRORE.get(scale)
        if multiplier is None:  # pragma: no cover - alternation is built from the table
            continue

        rate = rates.get(currency)
        value_crore = number * multiplier * rate if rate is not None else None
        found.append(
            Amount(
                value_crore=value_crore,
                currency=currency,
                raw=match.group(0).strip(),
                original_value=number,
                scale=scale,
            )
        )
    return found


def largest_amount(
    text: str, usd_inr: float | None = None, fx: dict[str, float] | None = None
) -> Amount | None:
    """The biggest usable figure in the text.

    Heuristic, and stated as one: filings mention several numbers (order value,
    tenure, share counts, a per-share price) and the deal size is almost always
    the largest rupee figure. It is wrong often enough that the extracted value
    is echoed in the score rationale for eyeballing.
    """
    usable = [a for a in parse_amounts(text, usd_inr=usd_inr, fx=fx) if a.is_usable]
    if not usable:
        return None
    return max(usable, key=lambda a: a.value_crore or 0.0)


def parse_percentages(text: str) -> list[float]:
    """Every percentage in the text, as floats. Values above 100 are dropped."""
    out: list[float] = []
    for raw in _PERCENT_RE.findall(text or ""):
        try:
            value = float(raw)
        except ValueError:  # pragma: no cover
            continue
        if 0.0 <= value <= 100.0:
            out.append(value)
    return out


# ---------------------------------------------------------------------------
# Credit rating scales
# ---------------------------------------------------------------------------

#: Indian long-term rating ladder, best to worst. Index difference = notch delta.
RATING_LADDER: tuple[str, ...] = (
    "AAA", "AA+", "AA", "AA-",
    "A+", "A", "A-",
    "BBB+", "BBB", "BBB-",
    "BB+", "BB", "BB-",
    "B+", "B", "B-",
    "C", "D",
)

_RATING_INDEX = {grade: i for i, grade in enumerate(RATING_LADDER)}

#: Anything at or above BBB- is investment grade. Crossing this line repriced
#: the issuer's cost of debt far more than a within-band notch move.
INVESTMENT_GRADE_FLOOR = _RATING_INDEX["BBB-"]

# Agency prefixes are stripped so "CRISIL AA+" and "[ICRA]AA+" both parse.
_AGENCY_RE = re.compile(
    r"\b(crisil|icra|care|india\s*ratings|ind[\s-]*ra|brickwork|acuite|infomerics)\b[\s:\]]*",
    re.IGNORECASE,
)
# The trailing guard is a lookahead, not \b: after "AA+" the next character is
# usually "/" or a space, and \b never matches between "+" and a non-word char.
# With \b the regex silently backtracked to "AA", turning every suffixed grade
# into its unsuffixed neighbour and corrupting the notch delta.
_RATING_TOKEN_RE = re.compile(r"\b(AAA|AA[+-]?|A[+-]?|BBB[+-]?|BB[+-]?|B[+-]?|C|D)(?![A-Za-z0-9])")


def parse_ratings(text: str) -> list[str]:
    """Rating grades mentioned, in order of appearance.

    Case-sensitive on the grade token by design: lowercasing would make the "a"
    in ordinary prose a rating.
    """
    cleaned = _AGENCY_RE.sub(" ", text or "")
    return [m.group(1) for m in _RATING_TOKEN_RE.finditer(cleaned)]


@dataclass(frozen=True, slots=True)
class RatingChange:
    from_grade: str
    to_grade: str
    notches: int  # positive = upgrade, negative = downgrade
    crosses_investment_grade: bool

    @property
    def is_upgrade(self) -> bool:
        return self.notches > 0


def parse_rating_change(text: str) -> RatingChange | None:
    """Infer a rating transition from "from X to Y" phrasing.

    Returns ``None`` when only one grade is present (a reaffirmation, or a new
    rating) -- no transition means no notch delta to score.
    """
    grades = parse_ratings(text)
    if len(grades) < 2:
        return None

    lowered = (text or "").lower()
    from_grade, to_grade = grades[0], grades[1]

    # "upgraded ... from A to B" is the normal order, but "revised to B from A"
    # inverts it. Trust an explicit "from"/"to" ordering when both appear.
    from_pos, to_pos = lowered.find(" from "), lowered.find(" to ")
    if 0 <= to_pos < from_pos:
        from_grade, to_grade = grades[1], grades[0]

    before, after = _RATING_INDEX[from_grade], _RATING_INDEX[to_grade]
    # Ladder is best-to-worst, so a *lower* index is better: moving down the
    # index is a downgrade.
    notches = before - after
    crosses = (before <= INVESTMENT_GRADE_FLOOR) != (after <= INVESTMENT_GRADE_FLOOR)
    return RatingChange(
        from_grade=from_grade, to_grade=to_grade, notches=notches, crosses_investment_grade=crosses
    )
