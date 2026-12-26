"""scon-7z0: `inspect <star>` and `events` commands in SpaceConquestTUI.

Interface assumed by these tests
--------------------------------
- Commands are typed into the TUI Input and submitted (as a player would);
  output is read from the TerminalPanel's RichLog lines (plain text).
- `inspect <id>` / `i <id>`, `events` / `ev`; star IDs are case-insensitive.
- Output labels are exactly as in the spec: `Owner: You|Opponent|NPC|Unowned`,
  `RU: <n>`, `Ships: <n>|Unknown`, `Home Star`,
  `Status: Unvisited (RU/Owner/Ships unknown)`, coordinates as `(x, y)`,
  distance lines `From <ID>: dist <d> (<pct>% risk)`, `No events last turn.`
- Unknown star id: output contains `not found` and the typed id (uppercased or
  as typed); missing argument: output contains `usage` (case-insensitive).
  Neither may print `Unknown command`.
- Events: each combat shows its star_name, each hyperspace loss shows its ship
  count plus origin and dest IDs, each rebellion shows its star_name, each
  order error shows its text verbatim. Wording otherwise free.
- Help (`_show_help_inline`) lists `inspect <star>` and `events`.
"""

import asyncio

from textual.widgets import Input

from src.interface.tui_app import SpaceConquestTUI
from src.models.game import Game
from src.models.player import Player
from src.models.star import Star


def star(sid, x, y, ru, owner=None, ships=0, npc=0):
    s = Star(id=sid, name=f"Name{sid}", x=x, y=y, base_ru=ru, owner=owner, npc_ships=npc)
    if owner:
        s.stationed_ships = {owner: ships}
    return s


def make_game():
    stars = [
        star("A", 0, 0, 4, "p1", 7),  # p1 home
        star("B", 1, 0, 3, "p1", 5),
        star("C", 3, 0, 2, "p1", 6),
        star("D", 5, 0, 1, "p1", 8),
        star("E", 2, 0, 4, "p2", 17),  # unvisited, enemy-held
        star("F", 2, 1, 2, None, npc=4),  # visited NPC
        star("G", 8, 8, 3, "p2", 33),  # visited, p2 home
        star("H", 9, 9, 1),  # visited, empty
    ]
    players = {
        "p1": Player(id="p1", home_star="A", visited_stars={"A", "B", "C", "D", "F", "G", "H"}),
        "p2": Player(id="p2", home_star="G", visited_stars={"G", "E"}),
    }
    return Game(seed=1, turn=5, stars=stars, players=players)


def run_commands(game, commands):
    """Submit commands in the TUI; return the terminal panel text."""

    async def go():
        app = SpaceConquestTUI(game, "p1")
        async with app.run_test(size=(160, 50)) as pilot:
            await pilot.pause()
            for cmd in commands:
                inp = app.query_one(Input)
                inp.value = cmd
                await pilot.press("enter")
                await pilot.pause()
            return "\n".join(line.text for line in app.terminal_panel.lines)

    return asyncio.run(go())


def after_echo(text, cmd):
    """Output following the last echo of `cmd`."""
    return text.split(f"> {cmd}")[-1]


# --- Criterion 1: what inspect shows per star kind ---


def test_criterion_1_controlled_star_shows_coords_ru_exact_ships():
    out = after_echo(run_commands(make_game(), ["inspect B"]), "inspect B")
    assert "NameB" in out
    assert "(1, 0)" in out
    assert "Owner: You" in out
    assert "RU: 3" in out
    assert "Ships: 5" in out
    assert "Home Star" not in out


def test_criterion_1_controlled_home_star_is_marked():
    out = after_echo(run_commands(make_game(), ["inspect A"]), "inspect A")
    assert "Owner: You" in out and "RU: 4" in out and "Ships: 7" in out
    assert "Home Star" in out


def test_criterion_1_alias_i_and_case_insensitive_id():
    out = after_echo(run_commands(make_game(), ["i b"]), "i b")
    assert "Owner: You" in out and "Ships: 5" in out


def test_criterion_1_visited_npc_star_hides_ships():
    out = after_echo(run_commands(make_game(), ["inspect F"]), "inspect F")
    assert "(2, 1)" in out
    assert "Owner: NPC" in out
    assert "RU: 2" in out
    assert "Ships: Unknown" in out
    assert "Home Star" not in out


def test_criterion_1_visited_opponent_home_hides_ships():
    out = after_echo(run_commands(make_game(), ["inspect G"]), "inspect G")
    assert "(8, 8)" in out
    assert "Owner: Opponent" in out
    assert "RU: 3" in out
    assert "Ships: Unknown" in out
    assert "33" not in out
    assert "Home Star" in out


def test_criterion_1_visited_empty_star_is_unowned():
    out = after_echo(run_commands(make_game(), ["inspect H"]), "inspect H")
    assert "Owner: Unowned" in out
    assert "RU: 1" in out
    assert "Ships: Unknown" in out


def test_criterion_1_unvisited_star_hides_ru_owner_ships():
    out = after_echo(run_commands(make_game(), ["inspect E"]), "inspect E")
    assert "(2, 0)" in out
    assert "Status: Unvisited (RU/Owner/Ships unknown)" in out
    assert "RU: 4" not in out
    assert "17" not in out
    assert "Opponent" not in out
    assert "Owner:" not in out


# --- Criterion 2: distance/risk and errors ---


def test_criterion_2_distance_and_risk_from_three_nearest_controlled():
    # E at (2,0): B dist 1, C dist 1, A dist 2, D dist 3 (excluded).
    out = after_echo(run_commands(make_game(), ["inspect E"]), "inspect E")
    assert "From B: dist 1 (2% risk)" in out
    assert "From C: dist 1 (2% risk)" in out
    assert "From A: dist 2 (4% risk)" in out
    assert "From D" not in out


def test_criterion_2_controlled_star_excludes_itself_from_distances():
    # B at (1,0): A 1, C 2, D 4 (16%); B itself not listed.
    out = after_echo(run_commands(make_game(), ["inspect B"]), "inspect B")
    assert "From A: dist 1 (2% risk)" in out
    assert "From C: dist 2 (4% risk)" in out
    assert "From D: dist 4 (16% risk)" in out
    assert "From B" not in out


def test_criterion_2_unknown_star_shows_error_without_crashing():
    text = run_commands(make_game(), ["inspect ZZ", "i Q", "status"])
    first = after_echo(text, "inspect ZZ").split("> i Q")[0]
    assert "not found" in first.lower()
    assert "ZZ" in first.upper()
    assert "unknown command" not in first.lower()
    assert "not found" in after_echo(text, "i Q").split("> status")[0].lower()
    # app still alive and answering after the errors
    assert after_echo(text, "status").strip()


def test_criterion_2_missing_argument_shows_usage_error():
    text = run_commands(make_game(), ["inspect", "i"])
    first = after_echo(text, "inspect").split("> i")[0]
    assert "usage" in first.lower()
    assert "unknown command" not in first.lower()
    assert "usage" in after_echo(text, "i").lower()


# --- Criterion 3: events ---


def events_game():
    g = make_game()
    g.combats_last_turn = [
        {
            "star_id": "B",
            "star_name": "Mine Fight",
            "combat_type": "pvp",
            "attacker": "p2",
            "defender": "p1",
            "attacker_ships": 5,
            "defender_ships": 3,
            "winner": "attacker",
            "attacker_survivors": 3,
            "defender_survivors": 0,
            "attacker_losses": 2,
            "defender_losses": 3,
            "control_before": "p1",
            "control_after": "p2",
            "simultaneous": False,
            "arriving_fleets": [("p2", "E", 5)],
        },
        {
            "star_id": "G",
            "star_name": "Hidden Fight",
            "combat_type": "npc",
            "attacker": "p2",
            "defender": "npc",
            "attacker_ships": 5,
            "defender_ships": 3,
            "winner": "attacker",
            "attacker_survivors": 3,
            "defender_survivors": 0,
            "attacker_losses": 2,
            "defender_losses": 3,
            "control_before": None,
            "control_after": "p2",
            "simultaneous": False,
            "arriving_fleets": [("p2", "E", 5)],
        },
    ]
    g.hyperspace_losses_last_turn = [
        {"fleet_id": "p1-001", "owner": "p1", "ships": 12, "origin": "A", "dest": "D"},
        {"fleet_id": "p2-001", "owner": "p2", "ships": 77, "origin": "G", "dest": "H"},
    ]
    g.rebellions_last_turn = [
        {
            "star": "C",
            "star_name": "Mine Rebels",
            "owner": "p1",
            "ru": 2,
            "garrison_before": 1,
            "rebel_ships": 2,
            "outcome": "lost",
            "garrison_after": 0,
            "rebel_survivors": 1,
        },
        {
            "star": "G",
            "star_name": "Their Rebels",
            "owner": "p2",
            "ru": 2,
            "garrison_before": 1,
            "rebel_ships": 2,
            "outcome": "lost",
            "garrison_after": 0,
            "rebel_survivors": 1,
        },
    ]
    g.order_errors = {"p1": ["Bad order text xyz"], "p2": ["Other secret error"]}
    return g


def check_events(out):
    assert "Mine Fight" in out
    assert "12" in out and "A" in out and "D" in out
    assert "Mine Rebels" in out
    assert "Bad order text xyz" in out
    assert "No events last turn." not in out
    # fog: nothing from the opponent's private events
    assert "Hidden Fight" not in out
    assert "77" not in out
    assert "Their Rebels" not in out
    assert "Other secret error" not in out


def test_criterion_3_events_shows_fog_filtered_summaries():
    check_events(after_echo(run_commands(events_game(), ["events"]), "events"))


def test_criterion_3_ev_alias_matches_events():
    check_events(after_echo(run_commands(events_game(), ["ev"]), "ev"))


def test_criterion_3_events_empty_prints_no_events():
    out = after_echo(run_commands(make_game(), ["events"]), "events")
    assert "No events last turn." in out


def test_criterion_3_ev_empty_prints_no_events():
    out = after_echo(run_commands(make_game(), ["ev"]), "ev")
    assert "No events last turn." in out


def test_criterion_3_only_opponent_events_count_as_empty():
    g = make_game()
    g.hyperspace_losses_last_turn = [
        {"fleet_id": "p2-001", "owner": "p2", "ships": 77, "origin": "G", "dest": "H"}
    ]
    out = after_echo(run_commands(g, ["events"]), "events")
    assert "No events last turn." in out


# --- Criterion 4: help ---


def test_criterion_4_help_lists_inspect_and_events():
    out = after_echo(run_commands(make_game(), ["help"]), "help")
    assert "inspect <star>" in out
    assert "events" in out
