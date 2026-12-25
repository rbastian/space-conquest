"""scon-jsn.1: legacy cleanup (criterion 1) and server/frontend fog (criterion 5).

Interface assumed by these tests
--------------------------------
Nothing new. `GameSession.get_state_for_human(player_id)` and
`get_last_turn_events(player_id)` keep their names and JSON shape, except that a
previously visited unowned star now has `visited: true`, `baseRU`, the live
`owner` ("p1", "p2" or null), `isHome`, and `ships: null`. A rebellion involves a
player's stars when its `owner` field (as written by `turn_executor.py`) is that
player. The tooltip tests run the real `frontend/game.js` in Node (on PATH) and
call `GameController.showTooltip(star, x, y)`.
"""

import asyncio
import dataclasses
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from src.interface.display import DisplayManager
from src.models.game import Game
from src.server.session import GameSessionManager

ROOT = Path(__file__).resolve().parent.parent
REMOVED_FIELDS = ("agent_memory", "combats_history", "p2_model_id")


# --- Criterion 1: legacy cleanup ---


@pytest.mark.parametrize("name", REMOVED_FIELDS)
def test_criterion_1_game_no_longer_defines(name):
    assert name not in {f.name for f in dataclasses.fields(Game)}


@pytest.mark.parametrize("name", REMOVED_FIELDS)
def test_criterion_1_no_source_mentions_removed_field_of_game(name):
    needle = f"game.{name}" if name == "p2_model_id" else name
    paths = [ROOT / "game.py", *(ROOT / "src").rglob("*.py")]
    found = [str(p.relative_to(ROOT)) for p in paths if needle in p.read_text("utf-8")]
    assert found == []


def test_criterion_1_tui_demo_no_longer_sets_p2_model_id():
    source = (ROOT / "src" / "interface" / "tui_app.py").read_text("utf-8")
    assert "p2_model_id" not in source


def test_criterion_1_obsolete_spec_is_deleted():
    assert not (ROOT / "specs" / "anthropic_sdk_agent_spec.md").exists()


def test_criterion_1_display_names_without_a_model_id():
    # An unbound game has no controller specs, so both seats default to human (scon-108).
    game = Game(seed=42, turn=1)
    display = DisplayManager()
    assert display._get_display_name("p1", game) == "Commander (P1)"
    assert display._get_display_name("p2", game) == "Commander (P2)"


# --- Criterion 5: web server ---


@pytest.fixture
def session():
    return asyncio.run(GameSessionManager().create_session(seed=42))


def other(seat):
    return "p2" if seat == "p1" else "p1"


def view(session, seat, star_id):
    state = session.get_state_for_human(seat)
    return next(s for s in state["stars"] if s["id"] == star_id)


def intel(star):
    return (star["visited"], star["owner"], star["ships"], star["baseRU"], star["isHome"])


def neutral(session):
    return next(s for s in session.game.stars if s.owner is None)


@pytest.mark.parametrize("seat", ["p1", "p2"])
def test_criterion_5_visited_enemy_home_hides_only_its_garrison(session, seat):
    enemy_home = session.game.players[other(seat)].home_star
    star = next(s for s in session.game.stars if s.id == enemy_home)
    assert intel(view(session, seat, enemy_home)) == (False, None, 0, 0, False)

    session.game.players[seat].visited_stars.add(enemy_home)

    assert intel(view(session, seat, enemy_home)) == (True, other(seat), None, star.base_ru, True)


def test_criterion_5_visited_neutral_star_shows_live_owner(session):
    star = neutral(session)
    session.game.players["p1"].visited_stars.add(star.id)
    assert intel(view(session, "p1", star.id)) == (True, None, None, star.base_ru, False)

    star.owner = "p2"
    star.npc_ships = 0
    star.stationed_ships = {"p2": 5}
    assert intel(view(session, "p1", star.id)) == (True, "p2", None, star.base_ru, False)


def test_criterion_5_controlled_star_still_shows_its_ships(session):
    home = session.game.players["p1"].home_star
    star = next(s for s in session.game.stars if s.id == home)
    assert intel(view(session, "p1", home)) == (
        True,
        "p1",
        star.stationed_ships["p1"],
        star.base_ru,
        True,
    )


@pytest.mark.parametrize(
    ("seat", "expected"),
    [("p1", ["W", "X", "Y"]), ("p2", ["W", "X", "Y", "Z"])],
)
def test_criterion_5_combat_events_are_filtered_by_participation(session, seat, expected):
    session.game.combats_last_turn = [
        {"star_id": "W", "attacker": "p2", "defender": "p1"},
        {"star_id": "X", "attacker": "p1", "defender": "p2"},
        {"star_id": "Y", "attacker": "combined", "defender": "npc"},
        {"star_id": "Z", "attacker": "p2", "defender": "npc"},
    ]
    # p1 has visited Z but took no part; neither player has visited W, X or Y.
    session.game.players["p1"].visited_stars.add("Z")

    events = session.get_last_turn_events(seat)

    assert [c["star_id"] for c in events["combat"]] == expected


@pytest.mark.parametrize("seat", ["p1", "p2"])
def test_criterion_5_rebellion_events_are_the_players_own(session, seat):
    lost = neutral(session).id  # rebelled from p1, so it is now an NPC star
    for player in session.game.players.values():
        player.visited_stars.add(lost)
    session.game.rebellions_last_turn = [{"star": lost, "owner": "p1"}]

    events = session.get_last_turn_events(seat)

    assert [r["star"] for r in events["rebellions"]] == ([lost] if seat == "p1" else [])


# --- Criterion 5: frontend tooltip ---

HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const { source, star } = JSON.parse(fs.readFileSync(0, 'utf8'));
function stub() {
    const store = {};
    return new Proxy(function () {}, {
        get(_, key) {
            if (key === Symbol.toPrimitive) return () => 0;
            if (key === 'then') return undefined;
            if (!(key in store)) store[key] = key === 'children' ? [] : stub();
            return store[key];
        },
        set(_, key, value) { store[key] = value; return true; },
        apply() { return stub(); },
    });
}
const document = {
    getElementById: stub, querySelector: stub, querySelectorAll: () => [],
    createElement: stub, createTextNode: stub, addEventListener() {},
};
const location = { search: '', origin: 'http://test', host: 'test', protocol: 'http:',
    href: 'http://test/' };
const window = { location, innerWidth: 1000, innerHeight: 1000,
    history: { pushState() {} }, addEventListener() {} };
const context = vm.createContext({
    window, document, URL, URLSearchParams, navigator: {},
    console: { log() {}, warn() {}, error() {} },
    requestAnimationFrame() {}, setTimeout() {}, setInterval() {},
});
vm.runInContext(source + '\n;globalThis.GameController = GameController;', context);
const game = new context.GameController();
game.tooltip = {
    innerHTML: '', style: {}, classList: { add() {}, remove() {} },
    getBoundingClientRect: () => ({ width: 10, height: 10 }),
};
game.showTooltip(star, 0, 0);
process.stdout.write(game.tooltip.innerHTML);
"""


def ships_row(ships):
    node = shutil.which("node")
    assert node, "node is required to run frontend/game.js"
    star = {
        "name": "Vega",
        "gridX": 1,
        "gridY": 2,
        "visited": True,
        "owner": 2,
        "ships": ships,
        "baseRU": 3,
        "isHome": False,
    }
    source = (ROOT / "frontend" / "game.js").read_text("utf-8")
    result = subprocess.run(
        [node, "-e", HARNESS],
        input=json.dumps({"source": source, "star": star}),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.split("SHIPS:</span>")[1].split("</div>")[0].strip()


@pytest.mark.parametrize(("ships", "shown"), [(None, "UNKNOWN"), (0, "0"), (5, "5")])
def test_criterion_5_tooltip_ship_count(ships, shown):
    assert ships_row(ships) == shown
