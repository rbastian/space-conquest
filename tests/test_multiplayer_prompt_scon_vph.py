"""Tests for scon-vph: v1 AI players are told the real game in 3-4 seat matches.

Interface assumed by these tests
- ``build_system_prompt(lessons, memory=..., num_players=n)`` in
  ``src.players.llm_v1_common`` (existing signature) returns a multiplayer
  variant of the rules for n in (3, 4). Its "Tactical Summary Fields" section
  lists fields as bullets ``- `name`: ...`` and the section ends at the blank
  line before "Tools & Turn Workflow:".
- ``compute_tactical_summary(obs)`` in ``src.players.tactical``: for
  ``len(obs.seats) > 2`` the result has ``enemy_homes`` (list of
  ``{"star_id", "owner_seat"}``) instead of ``enemy_home``; each ``enemy_stars``
  entry has ``owner_seat``; each ``enemy_home_candidates`` entry has
  ``corner_distance`` instead of ``opposite_corner_distance``.
- Multiplayer corners are the corners of the 14x12 board:
  (0,0), (13,0), (0,11), (13,11). A home's corner is the nearest corner.
- When every other corner is accounted for, candidates are ranked by
  (distance, star_id); only ordering and the presence of the ``corner_distance``
  key are asserted there (its value is not).
"""

from __future__ import annotations

import re
import subprocess

import pytest

from src.env.observation import ObservedStar, PlayerObservation
from src.players.llm_v1_common import (
    DIPLOMACY_PROMPT,
    SYSTEM_PROMPT,
    build_system_prompt,
    format_lessons_section,
)
from src.players.tactical import compute_tactical_summary

MEMORY_SENTENCE = (
    "\n\nMemory contains past observations, orders and your notes, which you can "
    "rewrite each turn with the optional notes field in finalize_turn."
)


# ---------------------------------------------------------------- AC1
@pytest.mark.parametrize("lessons", [None, [], ["Expand early.", "Guard home."]])
@pytest.mark.parametrize("memory", [False, True])
def test_ac1_two_player_prompt_byte_identical(lessons, memory):
    section = format_lessons_section(lessons or [])
    expected = f"{SYSTEM_PROMPT}\n\n{section}" if section else SYSTEM_PROMPT
    if memory:
        expected += MEMORY_SENTENCE
    assert build_system_prompt(lessons, memory=memory, num_players=2) == expected
    assert build_system_prompt(lessons, memory=memory) == expected


# ---------------------------------------------------------------- AC2
@pytest.mark.parametrize("n", [3, 4])
def test_ac2_multiplayer_prompt_facts(n):
    p = build_system_prompt(None, num_players=n)
    for bad in ("two-player", "12x10", "18 stars", "`A` through `R`"):
        assert bad not in p
    for good in (f"{n}-player", "14x12", "26 stars", "`A` through `Z`"):
        assert good in p
    low = p.lower()
    assert "eliminated" in low
    assert "neutral" in low
    assert "last seat standing" in low
    assert "draw" in low
    assert "same turn" in low
    assert "150 turns" in p
    assert DIPLOMACY_PROMPT.format(n=n, others=n - 1) in p
    assert p.endswith(DIPLOMACY_PROMPT.format(n=n, others=n - 1))
    assert "owner_seat" in p


@pytest.mark.parametrize("n", [3, 4])
def test_ac2_order_lessons_memory_diplomacy(n):
    p = build_system_prompt(["Expand early."], memory=True, num_players=n)
    lessons = format_lessons_section(["Expand early."])
    i_less, i_mem = p.index(lessons), p.index(MEMORY_SENTENCE.strip())
    i_dip = p.index(DIPLOMACY_PROMPT.format(n=n, others=n - 1))
    assert i_less < i_mem < i_dip


# ---------------------------------------------------------------- AC3
def _bullets(prefixes):
    lines = SYSTEM_PROMPT.splitlines()
    out = []
    for pre in prefixes:
        out.append(next(ln for ln in lines if ln.startswith(pre)))
    return out


@pytest.mark.parametrize("n", [3, 4])
def test_ac3_shared_bullets_word_for_word(n):
    p = build_system_prompt(None, num_players=n)
    for line in _bullets(
        [
            "- Turn Sequence",
            "- Combat:",
            "- Production & Rebellion",
            "- Hyperspace Risk",
            "- Fleet Merging",
        ]
    ):
        assert line in p
    tools = SYSTEM_PROMPT[SYSTEM_PROMPT.index("Tools & Turn Workflow:") :]
    assert tools in p


# ---------------------------------------------------------------- obs helpers
CORNERS = [(0, 0), (13, 0), (0, 11), (13, 11)]


def _star(sid, x, y, *, owner=None, visited=False, home=False, seat=None, ru=2, ships=None):
    return ObservedStar(
        sid, sid, x, y, visited, owner, ru if visited else None, ships, home, owner_seat=seat
    )


def _obs(stars, *, seats=("p1", "p2", "p3", "p4"), placement="corners"):
    return PlayerObservation(
        turn=5,
        player_id="p1",
        home_star="A",
        winner=None,
        stars=tuple(stars),
        fleets=(),
        combats_last_turn=[],
        rebellions_last_turn=[],
        hyperspace_losses_last_turn=[],
        order_errors=[],
        home_placement=placement,
        num_players=len(seats),
        seats=tuple(seats),
    )


def _me():
    return _star("A", 0, 0, owner="me", visited=True, home=True, seat="p1", ru=4, ships=10)


def _enemy_home(sid, corner, seat):
    return _star(sid, *corner, owner="opponent", visited=True, home=True, seat=seat, ru=4)


# Unvisited probes: near (13,0), (0,11), (13,11) respectively, plus one near my own corner.
def _probes():
    return [
        _star("P", 12, 1),  # 1 from (13,0)
        _star("Q", 1, 10),  # 1 from (0,11)
        _star("R", 12, 10),  # 1 from (13,11)
        _star("S", 1, 1),  # 1 from my corner (0,0)
    ]


def _cands(summary):
    return summary["enemy_home_candidates"]


# ---------------------------------------------------------------- AC4
def test_ac4_keys_and_shapes_multiplayer():
    s = compute_tactical_summary(_obs([_me(), *_probes()]))
    assert "enemy_home" not in s
    assert s["enemy_homes"] == []
    assert s["enemy_stars"] == []
    for c in _cands(s):
        assert "corner_distance" in c
        assert "opposite_corner_distance" not in c


def test_ac4_zero_enemy_homes_ranks_toward_nearest_other_corner():
    s = compute_tactical_summary(_obs([_me(), *_probes()]))
    ids = [c["star_id"] for c in _cands(s)]
    # P, Q, R are each 1 from an unclaimed other corner; S is 10 from the nearest one.
    assert ids[-1] == "S"
    assert set(ids[:3]) == {"P", "Q", "R"}
    by = {c["star_id"]: c for c in _cands(s)}
    assert [by[k]["corner_distance"] for k in "PQR"] == [1, 1, 1]
    assert by["S"]["corner_distance"] == 10


def test_ac4_one_enemy_home_discovered():
    stars = [_me(), _enemy_home("Z", (13, 11), "p4"), *_probes()]
    s = compute_tactical_summary(_obs(stars))
    assert "enemy_home" not in s
    assert s["enemy_homes"] == [{"star_id": "Z", "owner_seat": "p4"}]
    assert s["enemy_stars"][0]["owner_seat"] == "p4"
    by = {c["star_id"]: c for c in _cands(s)}
    # (13,11) is claimed: R is now 10 from the nearest unclaimed corner.
    assert by["P"]["corner_distance"] == 1
    assert by["Q"]["corner_distance"] == 1
    assert by["R"]["corner_distance"] == 10
    ids = [c["star_id"] for c in _cands(s)]
    assert ids.index("R") > ids.index("P") and ids.index("R") > ids.index("Q")


def test_ac4_three_enemy_homes_discovered_sorted_by_distance():
    stars = [
        _me(),
        _enemy_home("Y", (13, 11), "p4"),
        _enemy_home("X", (13, 0), "p2"),
        _enemy_home("W", (0, 11), "p3"),
        *_probes(),
    ]
    s = compute_tactical_summary(_obs(stars))
    assert "enemy_home" not in s
    # Chebyshev from A(0,0): X=13, W=11, Y=13 -> W, then X and Y (tie broken by id).
    assert [h["star_id"] for h in s["enemy_homes"]] == ["W", "X", "Y"]
    assert {h["star_id"]: h["owner_seat"] for h in s["enemy_homes"]} == {
        "W": "p3",
        "X": "p2",
        "Y": "p4",
    }
    assert all(set(h) == {"star_id", "owner_seat"} for h in s["enemy_homes"])
    assert len(s["enemy_stars"]) == 3
    assert all("owner_seat" in e for e in s["enemy_stars"])
    # All other corners accounted for: nearest-first by distance from my stars.
    ids = [c["star_id"] for c in _cands(s)]
    assert ids == ["S", "P", "Q", "R"]
    assert all("corner_distance" in c for c in _cands(s))


def test_ac4_enemy_non_home_star_carries_owner_seat():
    stars = [_me(), _star("T", 5, 5, owner="opponent", visited=True, seat="p3"), *_probes()]
    s = compute_tactical_summary(_obs(stars, seats=("p1", "p2", "p3")))
    assert s["enemy_homes"] == []
    assert [e["owner_seat"] for e in s["enemy_stars"]] == ["p3"]


def test_ac4_random_placement_ranks_nearest_first():
    stars = [
        _me(),
        _star("F", 6, 6),  # distance 6 (>= RANDOM_HOME_MIN_DISTANCE)
        _star("G", 9, 3),  # 9
        _star("H", 3, 3),  # 3: too close to be a home, excluded
        _star("I", 7, 7),  # 7
    ]
    s = compute_tactical_summary(_obs(stars, placement="random"))
    assert "enemy_home" not in s
    assert [c["star_id"] for c in _cands(s)] == ["F", "I", "G"]
    assert all(c["corner_distance"] is None for c in _cands(s))
    assert all("opposite_corner_distance" not in c for c in _cands(s))


def test_ac4_two_player_summary_unchanged():
    stars = [
        _me(),
        _star("C", 5, 5, owner="opponent", visited=True),
        _star("D", 9, 8),
    ]
    s = compute_tactical_summary(_obs(stars, seats=("p1", "p2")))
    assert set(s) == {
        "controlled_stars",
        "enemy_home",
        "enemy_stars",
        "npc_targets",
        "expansion_candidates",
        "enemy_home_candidates",
    }
    assert s["enemy_home"] is None
    assert "owner_seat" not in s["enemy_stars"][0]
    assert set(s["enemy_stars"][0]) == {
        "star_id",
        "x",
        "y",
        "base_ru",
        "is_home",
        "distance",
        "nearest_controlled_star",
    }
    assert "opposite_corner_distance" in s["enemy_home_candidates"][0]
    assert "corner_distance" not in s["enemy_home_candidates"][0]


# ---------------------------------------------------------------- AC5
def _all_keys(value, out):
    if isinstance(value, dict):
        for k, v in value.items():
            out.add(k)
            _all_keys(v, out)
    elif isinstance(value, list):
        for v in value:
            _all_keys(v, out)


@pytest.mark.parametrize("n", [3, 4])
def test_ac5_prompt_field_names_exist_in_summary(n):
    p = build_system_prompt(None, num_players=n)
    start = p.index("Tactical Summary Fields")
    end = p.index("Tools & Turn Workflow:")
    section = p[start:end]
    names = set(re.findall(r"`([a-z][a-z0-9_]*)`", section))
    bullet_names = set(re.findall(r"^- `([a-z_]+)`", section, flags=re.M))
    assert {"enemy_homes", "enemy_stars", "enemy_home_candidates"} <= bullet_names
    assert "enemy_home" not in names
    assert "opposite_corner_distance" not in names
    assert {"owner_seat", "corner_distance"} <= names

    stars = [
        _me(),
        _enemy_home("Z", (13, 11), "p4"),
        _star("T", 5, 5, owner="opponent", visited=True, seat="p2"),
        _star("N", 3, 2, owner="npc", visited=True),
        *_probes(),
    ]
    summary = compute_tactical_summary(_obs(stars))
    keys: set[str] = set()
    _all_keys(summary, keys)
    # incoming_own_fleets is empty here, so its inner keys are not walked.
    keys |= {"ships", "eta_turn", "turns_away"}
    missing = names - keys
    assert not missing, f"prompt mentions fields absent from summary: {missing}"


# ---------------------------------------------------------------- AC6
def test_ac6_claude_v0_unchanged():
    try:
        base = subprocess.run(
            ["git", "merge-base", "HEAD", "main"], capture_output=True, text=True, check=True
        ).stdout.strip()
        diff = subprocess.run(
            ["git", "diff", base, "--", "src/players/claude_v0.py"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (subprocess.CalledProcessError, FileNotFoundError):
        pytest.skip("git/main not available")
    assert diff == ""
