"""Tests for compact shorthand move syntax (scon-xkr).

Interface assumed by these tests:
- ``CommandParser().parse(str)`` from ``src.interface.command_parser`` (existing
  API) accepts ``m <ships> <from> <to>`` and ``move <ships> <from> <to>``,
  case-insensitive, returning ``Order(from_star, to_star, ships)`` with star
  codes upper-cased.
- Malformed shorthand raises ``OrderParseError`` with ``ErrorType.SYNTAX_ERROR``.
- Non-positive ship counts raise ``OrderParseError`` (any error type).
"""

import pytest

from src.interface.command_parser import CommandParser, ErrorType, OrderParseError
from src.models.order import Order


@pytest.fixture
def parser():
    return CommandParser()


# --- Criterion 1: shorthand parses to the expected Order ---


def test_ac1_m_shorthand(parser):
    assert parser.parse("m 15 A S") == Order(from_star="A", to_star="S", ships=15)


def test_ac1_move_shorthand_lowercase(parser):
    assert parser.parse("move 15 a s") == Order(from_star="A", to_star="S", ships=15)


def test_ac1_m_shorthand_case_insensitive(parser):
    assert parser.parse("M 15 a S") == Order(from_star="A", to_star="S", ships=15)
    assert parser.parse("MOVE 15 A S") == Order(from_star="A", to_star="S", ships=15)


def test_ac1_extra_whitespace(parser):
    assert parser.parse("  m   15  A   S ") == Order(from_star="A", to_star="S", ships=15)


# --- Criterion 4: multi-letter and alphanumeric star codes ---


def test_ac4_multi_letter_star_codes(parser):
    assert parser.parse("m 5 ab cd") == Order(from_star="AB", to_star="CD", ships=5)


def test_ac4_alphanumeric_star_codes(parser):
    assert parser.parse("move 7 a1 b2") == Order(from_star="A1", to_star="B2", ships=7)


def test_ac4_single_ship(parser):
    assert parser.parse("m 1 A B").ships == 1


# --- Criterion 2: malformed shorthand ---


@pytest.mark.parametrize("cmd", ["m 15 A", "m foo A S", "move 15 A", "move foo A S", "m 15"])
def test_ac2_malformed_is_syntax_error(parser, cmd):
    with pytest.raises(OrderParseError) as exc_info:
        parser.parse(cmd)
    assert exc_info.value.error_type == ErrorType.SYNTAX_ERROR


@pytest.mark.parametrize("cmd", ["m 0 A S", "m -3 A S", "move 0 A S", "move -3 A S"])
def test_ac2_non_positive_ships_rejected(parser, cmd):
    with pytest.raises(OrderParseError):
        parser.parse(cmd)


# --- Criterion 3: existing forms unchanged ---


def test_ac3_natural_language_forms_still_work(parser):
    expected = Order(from_star="A", to_star="B", ships=5)
    assert parser.parse("move 5 ships from A to B") == expected
    assert parser.parse("move 5 from A to B") == expected
    assert parser.parse("attack B with 5 from A") == expected
    assert parser.parse("5 from A to B") == expected


def test_ac3_send_still_unknown(parser):
    with pytest.raises(OrderParseError) as exc_info:
        parser.parse("send 3 from E to F")
    assert exc_info.value.error_type == ErrorType.UNKNOWN_COMMAND


def test_ac3_unknown_command_still_unknown(parser):
    with pytest.raises(OrderParseError) as exc_info:
        parser.parse("xyz 15 A S")
    assert exc_info.value.error_type == ErrorType.UNKNOWN_COMMAND
