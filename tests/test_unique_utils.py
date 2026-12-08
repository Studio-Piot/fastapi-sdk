"""Tests for the unique value helpers."""

import re

from fastapi_sdk.utils.unique import is_blank, normalise, same_value, value_query


def _matches(query, value: str) -> bool:
    """Evaluate a ``value_query`` regex the way MongoDB would."""
    flags = re.IGNORECASE if "i" in query["$options"] else 0
    return re.search(query["$regex"], value, flags) is not None


def test_normalise_collapses_whitespace():
    assert normalise("  Smith   &  Co ") == "Smith & Co"
    assert normalise("Smith\t\n& Co") == "Smith & Co"


def test_normalise_without_whitespace_option_is_identity():
    assert (
        normalise("  Smith   &  Co ", normalise_whitespace=False) == "  Smith   &  Co "
    )


def test_normalise_leaves_non_strings():
    assert normalise(42) == 42
    assert normalise(None) is None


def test_is_blank():
    assert is_blank(None)
    assert is_blank("")
    assert is_blank("   ")
    assert not is_blank("a")
    assert not is_blank(0)


def test_same_value_defaults():
    assert same_value("Smith & Co", "  smith   &  CO ")
    assert not same_value("Smith & Co", "Smith Co")


def test_same_value_case_sensitive():
    assert not same_value("Smith", "smith", case_insensitive=False)
    assert same_value("Smith", " Smith ", case_insensitive=False)


def test_same_value_whitespace_sensitive():
    assert not same_value("Smith", " Smith ", normalise_whitespace=False)
    assert same_value("Smith", "smith", normalise_whitespace=False)


def test_same_value_non_strings():
    assert same_value(1, 1)
    assert not same_value(1, 2)
    assert not same_value("1", 1)


def test_value_query_matches_legacy_spacing_and_case():
    query = value_query("Smith & Co")
    assert _matches(query, "Smith & Co")
    assert _matches(query, "  smith   &\tco ")
    assert not _matches(query, "Smith & Co Ltd")
    assert not _matches(query, "Smith &Co")


def test_value_query_escapes_metacharacters():
    query = value_query("A.B (Ltd)*")
    assert _matches(query, "a.b (ltd)*")
    assert not _matches(query, "AxB (Ltd)")
    assert not _matches(query, "A.B Ltd")


def test_value_query_case_sensitive():
    query = value_query("Smith", case_insensitive=False)
    assert query["$options"] == ""
    assert _matches(query, "Smith")
    assert not _matches(query, "smith")


def test_value_query_whitespace_sensitive():
    query = value_query("Smith & Co", normalise_whitespace=False)
    assert _matches(query, "smith & co")
    assert not _matches(query, " Smith & Co")
    assert not _matches(query, "Smith  & Co")


def test_value_query_non_string_is_equality():
    assert value_query(42) == 42
