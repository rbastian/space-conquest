"""Contract tests for child "fog_persistence" (scon-b2j): fog of war,
determinism and save/load.

The group module is tests/property/test_fog_persistence.py.
"""

from __future__ import annotations

import random
from dataclasses import replace

import src.engine.turn_executor as turn_executor
import src.env.observation as observation
import src.utils.serialization as serialization
from tests.property._contract_helpers import (
    assert_hypothesis_tests,
    assert_property_catches,
    load_group,
)

MODULE = "test_fog_persistence"
REQUIRED = (
    "test_observation_reveals_only_known_info",
    "test_observation_ignores_hidden_state",
    "test_combat_reports_only_to_participants",
    "test_same_seed_same_orders_same_game",
    "test_save_load_round_trip",
    "test_save_load_save_is_stable",
    "test_save_load_mid_game_continuation",
)


def test_required_properties_exist_and_pass():
    assert_hypothesis_tests(load_group(MODULE), REQUIRED)


def _leak_unvisited_ru(monkeypatch):
    real = observation._observe_star

    def leaky(star, player_id, player_home_star, visited_stars, all_home_stars):
        obs = real(star, player_id, player_home_star, visited_stars, all_home_stars)
        if not obs.visited:
            obs = replace(obs, base_ru=star.base_ru)
        return obs

    monkeypatch.setattr(observation, "_observe_star", leaky)


def test_fog_property_catches_leaked_ru(monkeypatch):
    mod = load_group(MODULE)
    _leak_unvisited_ru(monkeypatch)
    assert_property_catches(mod.test_observation_reveals_only_known_info)


def test_non_interference_property_catches_leaked_ru(monkeypatch):
    mod = load_group(MODULE)
    _leak_unvisited_ru(monkeypatch)
    assert_property_catches(mod.test_observation_ignores_hidden_state)


def test_determinism_property_catches_unseeded_randomness(monkeypatch):
    """Production uses the operating system's randomness instead of the seat RNG."""
    mod = load_group(MODULE)
    real = turn_executor.process_production
    noise = random.SystemRandom()

    def noisy(game, rebelled_star_ids=None):
        game = real(game, rebelled_star_ids)
        game.ships_produced["p1"] += noise.randint(0, 10**9)
        return game

    monkeypatch.setattr(turn_executor, "process_production", noisy)
    assert_property_catches(mod.test_same_seed_same_orders_same_game)


def test_round_trip_property_catches_lost_visited_stars(monkeypatch):
    mod = load_group(MODULE)
    real = serialization._serialize_player

    def forgetful(player):
        data = real(player)
        data["visited_stars"] = []
        return data

    monkeypatch.setattr(serialization, "_serialize_player", forgetful)
    assert_property_catches(mod.test_save_load_round_trip)


def test_continuation_property_catches_lost_seat_dice(monkeypatch):
    mod = load_group(MODULE)
    real = serialization._serialize_game

    def no_dice(game):
        data = real(game)
        data.pop("seat_rng_states", None)
        return data

    monkeypatch.setattr(serialization, "_serialize_game", no_dice)
    assert_property_catches(mod.test_save_load_mid_game_continuation)


def test_combat_report_property_catches_leak_to_bystander(monkeypatch):
    """Every combat report is shown to both seats, even to a seat not in it."""
    mod = load_group(MODULE)
    monkeypatch.setattr(observation, "player_participated_in_combat", lambda combat, pid: True)
    assert_property_catches(mod.test_combat_reports_only_to_participants)


def test_resave_property_catches_drift_on_load(monkeypatch):
    """Loading drops each player's home star from visited_stars.

    The first save is right; the save of the loaded game differs from it.
    """
    mod = load_group(MODULE)
    real = serialization._deserialize_player

    def forgets_home(data):
        player = real(data)
        player.visited_stars.discard(player.home_star)
        return player

    monkeypatch.setattr(serialization, "_deserialize_player", forgets_home)
    assert_property_catches(mod.test_save_load_save_is_stable)
