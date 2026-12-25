"""Contract tests for child "orders" (scon-b2j): order validation.

The group module is tests/property/test_orders.py.
"""

from __future__ import annotations

from dataclasses import replace

from src.engine.turn_executor import TurnExecutor
from tests.property._contract_helpers import (
    assert_hypothesis_tests,
    assert_property_catches,
    load_group,
)

MODULE = "test_orders"
REQUIRED = (
    "test_over_commitment_rejects_whole_set",
    "test_lenient_individual_errors",
    "test_malformed_orders_never_crash",
    "test_orders_do_not_touch_other_seat",
    "test_same_route_orders_merge_into_one_fleet",
)


def test_required_properties_exist_and_pass():
    assert_hypothesis_tests(load_group(MODULE), REQUIRED)


def test_over_commitment_property_catches_missing_check(monkeypatch):
    """The set-level over-commitment check is gone (each order is still checked alone)."""
    mod = load_group(MODULE)
    monkeypatch.setattr(TurnExecutor, "_check_over_commitment", lambda self, *a, **k: None)
    assert_property_catches(mod.test_over_commitment_rejects_whole_set)


def test_lenient_property_catches_wrongly_rejected_orders(monkeypatch):
    """Valid one-ship orders are rejected as if they were invalid."""
    mod = load_group(MODULE)
    real = TurnExecutor._validate_single_order

    def picky(self, game, player_id, order, star_dict):
        real(self, game, player_id, order, star_dict)
        if order.ships == 1:
            raise ValueError("mutant: one-ship orders rejected")

    monkeypatch.setattr(TurnExecutor, "_validate_single_order", picky)
    assert_property_catches(mod.test_lenient_individual_errors)


def test_merge_property_catches_one_fleet_per_order(monkeypatch):
    """Same-route orders are no longer merged: each valid order launches its own fleet.

    Everything else is kept (strict over-commitment check, lenient per-order
    errors with the same messages), so only the merge rule changes.
    """
    mod = load_group(MODULE)

    def unmerged(self, game, player_id, orders, star_dict):
        error = self._check_over_commitment(game, player_id, orders, star_dict)
        if error:
            return [error]
        errors = []
        for i, order in enumerate(orders):
            try:
                self._validate_single_order(game, player_id, order, star_dict)
            except ValueError as e:
                errors.append(
                    f"Order {i} ({order.from_star} -> {order.to_star}, "
                    f"{order.ships} ships): {str(e)}"
                )
                continue
            self._execute_order(game, player_id, replace(order), star_dict)
        return errors

    monkeypatch.setattr(TurnExecutor, "_process_player_orders", unmerged)
    assert_property_catches(mod.test_same_route_orders_merge_into_one_fleet)
