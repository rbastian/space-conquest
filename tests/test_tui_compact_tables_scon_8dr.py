"""scon-8dr: compact responsive Controlled Stars and Fleets tables in the TUI.

Interface assumed by these tests
--------------------------------
- `StarsTable` and `FleetsTable` (src/interface/tui_app.py) are built with no
  arguments, and `update_table(game, player_id)` ends in exactly one call to
  `self.update(text)` where `text` is a `str` (the tests capture that call).
- Lines are the `text.splitlines()`; the first non-blank line is the header
  (`Star  RU  Ships` / `Ships  Route  ETA`, compared by whitespace-split tokens).
- A star row is whitespace-separated tokens `<ID>[*] <RU> <ships>`; a fleet row
  is `<ships> <origin>-><dest> T<turn>` with turn = game.turn + dist_remaining.
  Any other line (e.g. a summary line) must not start with a token that looks
  like a star ID (one capital letter, optional `*`) or a fleet row.
- Empty tables contain `(none)` and no data rows.
- DisplayManager is untouched.
"""

import re

import pytest

from src.interface.display import DisplayManager
from src.interface.tui_app import FleetsTable, StarsTable
from src.models.fleet import Fleet
from src.models.game import Game
from src.models.player import Player
from src.models.star import Star

MAX_WIDTH = 22
STAR_ROW = re.compile(r"^([A-Z])(\*?)$")
FLEET_ROW = re.compile(r"^([A-Z])->([A-Z])$")


def capture(widget, game, pid):
    out = []
    widget.update = lambda text="", *a, **k: out.append(text)
    widget.update_table(game, pid)
    assert len(out) == 1 and isinstance(out[0], str)
    return out[0]


def make_game(stars, fleets=(), turn=20, home="C"):
    ids = "ABCDEFGHIJKLMNOPQR"
    st = []
    for i, (sid, ru, ships, owner) in enumerate(stars):
        s = Star(
            id=sid, name=f"Star{sid}", x=i % 12, y=i // 12, base_ru=ru, owner=owner, npc_ships=0
        )
        if owner:
            s.stationed_ships = {owner: ships}
        st.append(s)
    g = Game(seed=1, turn=turn, stars=st, fleets=list(fleets))
    g.players = {"p1": Player(id="p1", home_star=home), "p2": Player(id="p2", home_star="Z")}
    assert all(s in ids for s, *_ in stars)
    return g


def star_rows(text):
    rows = []
    for line in text.splitlines():
        t = line.split()
        if len(t) == 3 and (m := STAR_ROW.match(t[0])) and t[1].isdigit() and t[2].isdigit():
            rows.append((m.group(1), bool(m.group(2)), int(t[1]), int(t[2])))
    return rows


def fleet_rows(text):
    rows = []
    for line in text.splitlines():
        t = line.split()
        if (
            len(t) == 3
            and t[0].isdigit()
            and (m := FLEET_ROW.match(t[1]))
            and re.fullmatch(r"T\d+", t[2])
        ):
            o, d = m.groups()
            rows.append((int(t[0]), o, d, int(t[2][1:])))
    return rows


def fleet(fid, owner, ships, o, d, dist):
    return Fleet(
        id=fid, owner=owner, ships=ships, origin=o, dest=d, dist_remaining=dist, rationale=None
    )


# --- Criterion 1: StarsTable ---


def test_criterion_1_stars_header_and_spec_example_rows():
    g = make_game([("A", 2, 9, "p1"), ("C", 4, 18, "p1"), ("B", 1, 5, "p2")])
    text = capture(StarsTable(), g, "p1")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    assert lines[0].split() == ["Star", "RU", "Ships"]
    assert star_rows(text) == [("C", True, 4, 18), ("A", False, 2, 9)]


def test_criterion_1_stars_home_first_then_alphabetical():
    g = make_game(
        [
            ("A", 1, 1, "p1"),
            ("B", 2, 2, "p1"),
            ("D", 3, 3, "p1"),
            ("E", 1, 4, "p1"),
            ("C", 4, 7, "p1"),
        ],
        home="D",
    )
    rows = star_rows(capture(StarsTable(), g, "p1"))
    assert [r[0] for r in rows] == ["D", "A", "B", "C", "E"]
    assert [r[1] for r in rows] == [True, False, False, False, False]


def test_criterion_1_stars_only_own_stars_listed():
    g = make_game([("A", 2, 9, "p1"), ("B", 3, 8, "p2"), ("C", 1, 0, None)], home="A")
    assert [r[0] for r in star_rows(capture(StarsTable(), g, "p1"))] == ["A"]


def test_criterion_1_stars_each_line_single_and_within_22_columns():
    g = make_game([("A", 4, 999, "p1"), ("C", 4, 18, "p1")], home="C")
    text = capture(StarsTable(), g, "p1")
    assert all(len(ln) <= MAX_WIDTH for ln in text.splitlines()), text
    assert len(star_rows(text)) == 2


def test_criterion_1_stars_edge_18_stars_999_ships():
    ids = "ABCDEFGHIJKLMNOPQR"
    g = make_game([(s, 4, 999, "p1") for s in ids], home="R")
    text = capture(StarsTable(), g, "p1")
    assert all(len(ln) <= MAX_WIDTH for ln in text.splitlines()), text
    rows = star_rows(text)
    assert [r[0] for r in rows] == ["R"] + list(ids[:-1])
    assert all(r[2] == 4 and r[3] == 999 for r in rows)


def test_criterion_1_stars_edge_zero_ships():
    g = make_game([("A", 1, 0, "p1")], home="A")
    assert star_rows(capture(StarsTable(), g, "p1")) == [("A", True, 1, 0)]


# --- Criterion 2: FleetsTable ---


def test_criterion_2_fleets_header_and_spec_example_row():
    g = make_game([("A", 1, 1, "p1")], fleets=[fleet("p1-001", "p1", 10, "A", "S", 6)], turn=20)
    text = capture(FleetsTable(), g, "p1")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    assert lines[0].split() == ["Ships", "Route", "ETA"]
    assert fleet_rows(text) == [(10, "A", "S", 26)]
    assert any(ln.split() == ["10", "A->S", "T26"] for ln in lines)


def test_criterion_2_fleets_sorted_by_arrival_then_fleet_id():
    fl = [
        fleet("p1-003", "p1", 3, "A", "B", 5),
        fleet("p1-002", "p1", 2, "A", "C", 2),
        fleet("p1-001", "p1", 1, "A", "D", 5),
        fleet("p1-004", "p1", 4, "B", "A", 1),
    ]
    g = make_game([("A", 1, 1, "p1")], fleets=fl, turn=10)
    rows = fleet_rows(capture(FleetsTable(), g, "p1"))
    assert rows == [(4, "B", "A", 11), (2, "A", "C", 12), (1, "A", "D", 15), (3, "A", "B", 15)]


def test_criterion_2_fleets_never_include_opponent():
    fl = [fleet("p1-001", "p1", 7, "A", "B", 2), fleet("p2-001", "p2", 55, "Q", "R", 1)]
    g = make_game([("A", 1, 1, "p1")], fleets=fl, turn=3)
    text = capture(FleetsTable(), g, "p1")
    assert fleet_rows(text) == [(7, "A", "B", 5)]
    assert "55" not in text and "Q->R" not in text


def test_criterion_2_fleets_each_line_within_22_columns_at_edges():
    fl = [fleet(f"p1-{i:03d}", "p1", 999, "R", "Q", 30 + i) for i in range(1, 8)]
    g = make_game([("A", 1, 1, "p1")], fleets=fl, turn=100)
    text = capture(FleetsTable(), g, "p1")
    assert all(len(ln) <= MAX_WIDTH for ln in text.splitlines()), text
    assert len(fleet_rows(text)) == 7
    assert fleet_rows(text)[0] == (999, "R", "Q", 131)


# --- Criterion 3: empty tables ---


def test_criterion_3_stars_none_when_no_stars():
    g = make_game([("B", 2, 4, "p2")], home="A")
    text = capture(StarsTable(), g, "p1")
    assert "(none)" in text
    assert star_rows(text) == []
    assert all(len(ln) <= MAX_WIDTH for ln in text.splitlines())


def test_criterion_3_fleets_none_when_no_fleets():
    g = make_game([("A", 1, 1, "p1")])
    text = capture(FleetsTable(), g, "p1")
    assert "(none)" in text
    assert fleet_rows(text) == []
    assert all(len(ln) <= MAX_WIDTH for ln in text.splitlines())


def test_criterion_3_fleets_none_when_only_opponent_fleets():
    g = make_game([("A", 1, 1, "p1")], fleets=[fleet("p2-001", "p2", 5, "Q", "R", 2)])
    text = capture(FleetsTable(), g, "p1")
    assert "(none)" in text
    assert fleet_rows(text) == []


# --- Criterion 5 / design: CLI DisplayManager tables stay wide and unchanged ---


def test_design_display_manager_tables_still_wide_box_tables(capsys):
    g = make_game([("A", 2, 9, "p1")], fleets=[fleet("p1-001", "p1", 10, "A", "S", 6)], home="A")
    dm = DisplayManager()
    dm._show_controlled_stars(g.players["p1"], g)
    dm._show_fleets_in_transit(g.players["p1"], g)
    out = capsys.readouterr().out
    assert "│ Code │ Star Name           │ Resources │ Ships │" in out
    assert "│ Fleet ID │ Ships │ Origin │ Dest │ Arrives │" in out


@pytest.mark.parametrize("cls", [StarsTable, FleetsTable])
def test_design_tables_do_not_use_box_drawing(cls):
    g = make_game([("A", 2, 9, "p1")], fleets=[fleet("p1-001", "p1", 10, "A", "S", 6)], home="A")
    text = capture(cls(), g, "p1")
    assert not any(ch in text for ch in "┌┐└┘│─├┤┬┴┼")
