import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

NORMALIZER_VERSION = "conservative-1"
DATE_FIELDS = {"date_of_birth", "order_date"}


@dataclass(frozen=True)
class Normalized:
    value: str | None
    status: Literal["valid", "ambiguous", "invalid"] = "valid"
    reason: str | None = None


def normalize(field: str, raw: str) -> Normalized:
    value = " ".join(unicodedata.normalize("NFKC", raw).split())
    if not value or value.casefold() in {
        "unknown",
        "n/a",
        "not provided",
        "not recorded",
        "pending",
        "-",
    }:
        return Normalized(None, "invalid", "The source explicitly provides no usable value.")
    if field in DATE_FIELDS:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            try:
                return Normalized(date.fromisoformat(value).isoformat())
            except ValueError:
                return Normalized(None, "invalid", "The source date is not a valid calendar date.")
        for pattern in ("%d %B %Y", "%d %b %Y", "%B %d, %Y", "%b %d, %Y"):
            try:
                return Normalized(datetime.strptime(value, pattern).date().isoformat())
            except ValueError:
                pass
        match = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", value)
        if match:
            first, second, year = map(int, match.groups())
            if first != second and 1 <= first <= 12 and 1 <= second <= 12:
                return Normalized(
                    None,
                    "ambiguous",
                    "Both day/month and month/day are possible. Confirm the date from evidence.",
                )
            month, day = (second, first) if first > 12 else (first, second)
            try:
                return Normalized(date(year, month, day).isoformat())
            except ValueError:
                return Normalized(None, "invalid", "The source date is not a valid calendar date.")
        return Normalized(
            None, "ambiguous", "The date format is not supported without interpretation."
        )
    if field == "member_id":
        normalized = re.sub(r"[\s-]", "", value).upper()
        if not re.fullmatch(r"[A-Z0-9]{4,32}", normalized):
            return Normalized(
                None, "invalid", "The member identifier contains unsupported characters or length."
            )
        return Normalized(normalized)
    if field == "diagnosis_code":
        normalized = value.upper()
        if not re.fullmatch(r"[A-Z][0-9]{2}(?:\.[A-Z0-9]{1,4})?", normalized):
            return Normalized(
                None,
                "invalid",
                "Expected a single structured diagnosis code; no code was inferred.",
            )
        return Normalized(normalized)
    if field == "procedure_code":
        normalized = value.upper()
        if not re.fullmatch(r"(?:\d{5}|[A-Z]\d{4}|\d{4}[A-Z])", normalized):
            return Normalized(
                None,
                "invalid",
                "Expected a single structured procedure code; no code was inferred.",
            )
        return Normalized(normalized)
    return Normalized(value.casefold())
