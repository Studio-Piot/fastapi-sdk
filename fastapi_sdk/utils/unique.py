"""Helpers for comparing and querying values that must be unique.

Used by ``ModelController.unique_fields`` and exported so projects can apply the
same comparison rules elsewhere (for example when reporting existing duplicates).
"""

import re
from typing import Any


def normalise(value: Any, *, normalise_whitespace: bool = True) -> Any:
    """Trim a string and collapse runs of internal whitespace to one space.

    Non-string values, and strings when ``normalise_whitespace`` is False, are
    returned unchanged.
    """
    if normalise_whitespace and isinstance(value, str):
        return " ".join(value.split())
    return value


def is_blank(value: Any) -> bool:
    """Return True for ``None`` and for strings that are empty or only whitespace."""
    return value is None or (isinstance(value, str) and not value.strip())


def same_value(
    a: Any,
    b: Any,
    *,
    case_insensitive: bool = True,
    normalise_whitespace: bool = True,
) -> bool:
    """Return True when two values are equal under the unique-field comparison rules."""
    if isinstance(a, str) and isinstance(b, str):
        a = normalise(a, normalise_whitespace=normalise_whitespace)
        b = normalise(b, normalise_whitespace=normalise_whitespace)
        if case_insensitive:
            return a.lower() == b.lower()
        return a == b
    return a == b


def value_query(
    value: Any,
    *,
    case_insensitive: bool = True,
    normalise_whitespace: bool = True,
) -> Any:
    """Build the MongoDB condition matching values equal to ``value``.

    Strings become an anchored, escaped regex. With ``normalise_whitespace``, the
    regex also matches values stored before normalisation: surrounding whitespace
    is allowed and each space matches one or more whitespace characters. Other
    values are matched by plain equality.
    """
    if not isinstance(value, str):
        return value
    if normalise_whitespace:
        body = r"\s+".join(re.escape(part) for part in value.split())
        pattern = rf"^\s*{body}\s*$"
    else:
        pattern = rf"^{re.escape(value)}$"
    return {"$regex": pattern, "$options": "i" if case_insensitive else ""}
