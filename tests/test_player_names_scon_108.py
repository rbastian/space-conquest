"""Controller-based names across a whole match (scon-108).

Interface assumed by these tests
--------------------------------
get_player_display_name(seat, spec, seed) returns the name, optionally already
suffixed. GameOrchestrator binds controller_specs to its game at construction
so the existing display and TUI entry points can render it. Web state uses
displayNames keyed by seat, and updateUI shows both names in header text.
Stored names may omit the seat suffix. Visible labels always include it.
Criterion 12 is exercised by running pytest, ruff and ty themselves.
"""

import asyncio
import io
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from textual.widgets import Static

from game import ControllerAdapter, GameOrchestrator, _build_seat
from src.engine.combat import CombatEvent, RebellionEvent
from src.engine.map_generator import generate_map
from src.engine.movement import HyperspaceLoss
from src.env import arena
from src.env.trajectory import load_trajectory
from src.interface.display import DisplayManager
from src.interface.tui_app import SpaceConquestTUI
from src.learn import digest, reflect
from src.players.claude_common import MODEL_ALIASES
from src.players.claude_v0 import ClaudeV0Player
from src.players.claude_v1 import ClaudeV1Player
from src.players.gemini_v1 import GeminiV1Player
from src.players.openai_v1 import OpenAIV1Player
from src.server.main import app, sessions
from src.utils.naming import ADMIRAL_SURNAMES, get_player_display_name
from src.utils.serialization import load_game, save_game
from tests.test_claude_v0_scon_jsn_5 import FakeClient as V0Client
from tests.test_claude_v1_scon_jsn_6 import FakeClient
from tests.test_gemini_v1_scon_h19 import FakeGemini
from tests.test_openai_v1_scon_6j7 import FakeOpenAI

ROOT = Path(__file__).resolve().parents[1]
GEMINI = {"p1": "gemini:v1", "p2": "human"}
BOTS = {"p1": "Greedy Bot", "p2": "Passive Bot"}


def bare(name, seat):
    return name.removesuffix(f" ({seat.upper()})")


def name_for(seat, spec, seed: Any = 42):
    return bare(get_player_display_name(seat, spec, seed), seat)


def turn_request(client):
    """The first turn request: v1 players first make the pre-game naming request (scon-hb2)."""
    texts = [
        json.dumps(r, default=lambda obj: obj.model_dump(mode="json")) for r in client.requests
    ]
    return next(text for text in texts if "choose_identity" not in text)


def llm_label(seat, spec, word):
    """The label of an LLM seat whose identity pick fell back (scon-hb2): today's pool surname,
    the default title and the model word."""
    family = surname(name_for(seat, spec), word)
    return f"Admiral {family} [{word}] ({seat.upper()})"


def surname(name, word):
    assert name.startswith(f"Admiral {word} ")
    family = name.removeprefix(f"Admiral {word} ")
    assert family in ADMIRAL_SURNAMES
    return family


def match(specs):
    game = generate_map(42)
    game.turn = 1
    return GameOrchestrator(game, None, None, controller_specs=specs).game


def check_gemini(text):
    found = re.search(r"Admiral Hydrogen (\w+) \(P1\)", text)
    assert found and found[1] in ADMIRAL_SURNAMES, text
    assert "Commander (P2)" in text
    assert "Commander (P1)" not in text
    assert "p2 (p2)" not in text.lower()
    return found[0]


@pytest.fixture
def battle():
    return CombatEvent("B", "Rigel", "pvp", "p1", "p2", 10, 4, "attacker", 8, 0, 2, 4, "p2", "p1")


def test_ac1_ac6_gemini_first_tui_and_text_agree_on_headers_combat_and_result(battle, capsys):
    game = match(GEMINI)
    display = DisplayManager()

    async def play():
        tui = SpaceConquestTUI(game, "p2")
        async with tui.run_test(size=(180, 55)) as pilot:
            await pilot.pause()
            panel = tui.terminal_panel
            header = "\n".join(line.text for line in panel.lines)
            panel.clear()
            panel.add_combat_report(battle, game, "p2")
            combat = "\n".join(line.text for line in panel.lines)
            game.winner = "p1"
            report = display.format_final_turn(game, [battle], [])
            tui.show_result(game, game.turn, report)
            result = str(tui.result.query_one(Static).render())
            return header, combat, report, result

    header, combat, report, result = asyncio.run(play())
    assert any("Turn" in line and "Commander (P2)" in line for line in header.splitlines())
    admiral = check_gemini(header)
    assert check_gemini(combat) == admiral
    assert check_gemini(report) == admiral
    assert admiral in result.split(report)[0]
    assert report in result
    stats = display.format_statistics(game)
    assert check_gemini(stats) == admiral
    assert stats in result
    assert admiral == name_for("p1", GEMINI["p1"]) + " (P1)"
    capsys.readouterr()
    display.show_victory(game)
    assert check_gemini(capsys.readouterr().out) == admiral
    game.winner = None
    for seat, label in [("p1", admiral), ("p2", "Commander (P2)")]:
        display.show_turn_summary(game.players[seat], game)
        assert any(
            "Turn" in line and label in line for line in capsys.readouterr().out.splitlines()
        )
    display.display_combat_results([battle], game, "p2")
    assert check_gemini(capsys.readouterr().out) == admiral


def test_ac1_ac6_final_rebellion_and_hyperspace_owners():
    game = match(GEMINI)
    loss = HyperspaceLoss("f1", "p1", 4, "A", "B")
    revolt = RebellionEvent("C", "Rigel", "p2", 3, 1, 3, "lost", 0, 2)
    report = DisplayManager().format_final_turn(game, [], [revolt], hyperspace_losses=[loss])
    assert any("Commander (P2)" in line and "Rigel" in line for line in report.splitlines())
    assert any(
        "hyperspace" in line.lower() and "Admiral Hydrogen" in line and "(P1)" in line
        for line in report.splitlines()
    )


@pytest.mark.parametrize(
    "spec,expected",
    [("human", "Commander"), ("bot:greedy", "Greedy Bot"), ("bot:passive", "Passive Bot")],
)
@pytest.mark.parametrize("seat", ["p1", "p2"])
def test_ac2_names_follow_humans_and_bots_in_either_seat(spec, expected, seat):
    specs = {"p1": "human", "p2": "human", seat: spec}
    stats = DisplayManager().format_statistics(match(specs))
    assert f"{expected} ({seat.upper()})" in stats
    other = "P2" if seat == "p1" else "P1"
    assert f"Commander ({other})" in stats
    assert name_for(seat, spec) == expected


def test_ac3_ac5_opus_surnames_depend_on_seed_and_seat_only():
    specs = {"p1": "claude:v1:opus:lessons:memory", "p2": "claude:v1:opus"}
    stats = DisplayManager().format_statistics(match(specs))
    pairs = set()
    assert "Admiral Opus " in stats
    for seed in range(64):
        names = {pid: name_for(pid, spec, seed) for pid, spec in specs.items()}
        pair = tuple(surname(name, "Opus") for name in names.values())
        assert pair[0] != pair[1]
        pairs.add(pair)
        for pid, name, family in zip(specs, names.values(), pair):
            assert name_for(pid, specs[pid], seed) == name
            assert surname(name_for(pid, "gemini:v1", seed), "Hydrogen") == family
            if seed == 42:
                assert f"{name} ({pid.upper()})" in stats
    assert len(pairs) > 1


@pytest.mark.parametrize(
    "spec,word",
    [
        ("claude:v1", "Sonnet"),
        ("claude:v0", "Sonnet"),
        ("claude:v1:" + MODEL_ALIASES["opus"], "Opus"),
        ("claude:v0:haiku", "Haiku"),
        ("gemini:v1", "Hydrogen"),
        ("gemini:v1:hydrogen:memory", "Hydrogen"),
        ("gemini:v1:gemini-4-neon", "Neon"),
        ("openai:v1", "Sol"),
        ("openai:v1:sol:lessons", "Sol"),
        ("openai:v1:gpt-6.3-astra", "Astra"),
        ("claude:v1:unknown-model-id", "Claude"),
        ("gemini:v1:unknown-model-id", "Gemini"),
        ("openai:v1:unknown-model-id", "OpenAI"),
    ],
)
def test_ac4_model_words(spec, word):
    surname(name_for("p1", spec), word)


def test_ac5_independent_runs():
    script = """from src.utils.naming import get_player_display_name as name
print(name('p1','gemini:v1',42))"""
    outputs = [
        subprocess.check_output([sys.executable, "-c", script], cwd=ROOT, text=True)
        for _ in range(2)
    ]
    assert outputs[0] == outputs[1]
    assert "Admiral Hydrogen " in outputs[0]


@pytest.fixture
def trajectory(tmp_path):
    arena._run_single_match("bot:greedy", "bot:passive", 42, "p1", 2, "corners", tmp_path)
    (path,) = tmp_path.glob("*.jsonl")
    return path


def test_ac7_ac11_match_start_and_step_keys(trajectory):
    start, *records = load_trajectory(trajectory)
    assert start["type"] == "match_start"
    assert start["controllers"] == {"p1": "bot:greedy", "p2": "bot:passive"}
    steps = [r for r in records if r["type"] == "step"]
    assert {r["player_id"] for r in steps} == {"p1", "p2"}
    assert all(r["obs"]["player_id"] == r["player_id"] for r in steps)
    assert any(r["orders"] for r in steps)
    assert {pid: bare(n, pid) for pid, n in start["display_names"].items()} == BOTS


def write_records(path, records):
    path.write_text("".join(json.dumps(r) + "\n" for r in records))


def test_ac7_ac11_legacy_log_analysis_and_reflect(trajectory, tmp_path):
    records = load_trajectory(trajectory)
    for record in records:
        record["schema_version"] = 1
        record.pop("display_names", None)
        if "obs" in record:
            record["obs"].pop("display_names", None)
    write_records(trajectory, records)
    summary = digest.build_digest(load_trajectory(trajectory))
    assert "bot:greedy" in summary and "bot:passive" in summary
    assert (
        reflect.run_reflect(
            [trajectory],
            reviewer=lambda *_: "- Defend home.",
            lessons_path=tmp_path / "lessons.md",
            dry_run=True,
        )
        == 0
    )


@pytest.mark.parametrize(
    "spec,player_type,client_type,word",
    [
        ("claude:v0", ClaudeV0Player, V0Client, "Sonnet"),
        ("claude:v1", ClaudeV1Player, FakeClient, "Sonnet"),
        ("openai:v1", OpenAIV1Player, FakeOpenAI, "Sol"),
        ("gemini:v1", GeminiV1Player, FakeGemini, "Hydrogen"),
    ],
)
def test_ac7_ac8_both_llm_prompts_match_log(
    monkeypatch, tmp_path, spec, player_type, client_type, word
):
    clients = [client_type(), client_type()]
    players = iter(player_type(client=c) for c in clients)
    monkeypatch.setattr(arena, "create_controller", lambda spec, seed: next(players))
    arena._run_single_match(spec, spec, 42, "p1", 1, "corners", tmp_path)
    (path,) = tmp_path.glob("*.jsonl")
    start = load_trajectory(path)[0]
    for client in clients:
        request = turn_request(client)
        for pid in ("p1", "p2"):
            assert f"[{word}]" in request
            label = llm_label(pid, spec, word)
            assert label in request
            assert start["display_names"][pid] == label


@pytest.mark.parametrize("forbidden", [*BOTS.values(), *ADMIRAL_SURNAMES])
def test_ac10_reflect_rejects_names_and_even_unused_surnames(trajectory, tmp_path, forbidden):
    records = load_trajectory(trajectory)
    records[0]["display_names"] = BOTS
    write_records(trajectory, records)
    lessons = tmp_path / "lessons.md"
    requests = []

    def reviewer(system, user):
        requests.append(user)
        return f"- Defend against {forbidden.lower()} early."

    errors = io.StringIO()
    code = reflect.run_reflect([trajectory], reviewer=reviewer, lessons_path=lessons, err=errors)
    assert code == 1
    assert len(requests) == 2
    assert forbidden.lower() in errors.getvalue().lower()
    assert not lessons.exists()


def test_ac11_saved_seats_and_legacy_load(tmp_path):
    game = match(GEMINI)
    path = tmp_path / "save.json"
    save_game(game, str(path))
    data = json.loads(path.read_text())
    assert {pid: p["id"] for pid, p in data["players"].items()} == {"p1": "p1", "p2": "p2"}
    assert {s["owner"] for s in data["stars"] if s["owner"]} == {"p1", "p2"}
    for key in ("display_names", "controller_specs"):
        data.pop(key, None)
    path.write_text(json.dumps(data))
    restored = load_game(str(path))
    assert restored.players == game.players
    assert restored.stars == game.stars


# Exercise the real response conversion and header rendering, leaving canvas
# drawing, table rows and telemetry out of the DOM fixture.
WEB = (
    """
const window = {addEventListener() {}};
const elements = {};
const document = {getElementById(id) {
    return elements[id] ??= {textContent: '', classList: {add() {}, remove() {}}};
}};
"""
    + (ROOT / "frontend/game.js").read_text()
    + """
const response = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const controller = Object.create(GameController.prototype);
controller.gameId = response.gameId;
controller.gameState = {currentPlayer: response.playerId, orders: []};
for (const method of ['updateTelemetryIndicators', 'updateControlledStarsTable',
                      'updateFleetsTable', 'updateOrdersList']) controller[method] = () => {};
controller.loadStateFromResponse(response.state);
console.log(Object.values(elements).map(e => e.textContent).join(' '));
"""
)


def web_text(response):
    return subprocess.check_output(["node", "-e", WEB], input=json.dumps(response), text=True)


@pytest.mark.parametrize("seat", ["p1", "p2"])
def test_ac9_frontend_displays_supplied_names_from_either_view(seat):
    state = {
        "turn": 1,
        "phase": "AWAITING_ORDERS",
        "stars": [],
        "fleets": [],
        "displayNames": {"p1": "Admiral Hydrogen Vex (P1)", "p2": "Commander (P2)"},
    }
    text = web_text({"gameId": "match", "playerId": seat, "state": state})
    assert check_gemini(text) == "Admiral Hydrogen Vex (P1)"


@pytest.mark.parametrize("opponent", ["human", "bot:greedy", "gemini:v1"])
def test_ac9_ac11_server_state_to_web_matches_tui(opponent, monkeypatch):
    if opponent == "gemini:v1":
        monkeypatch.setattr(
            "src.server.main.create_controller",
            lambda spec, seed: GeminiV1Player(client=FakeGemini()),
        )
    with TestClient(app) as client:
        created = client.post("/api/games", json={"seed": 42, "opponent": opponent}).json()
        game_id = created["game_id"]
        try:
            assert set(created["seats"]) == {"p1", "p2"}
            for pid, seat in created["seats"].items():
                response = client.get(
                    f"/api/games/{game_id}/state", params={"token": seat["token"]}
                ).json()
                assert response["playerId"] == pid
                names = response["state"]["displayNames"]
                assert set(names) == {"p1", "p2"}
                specs = {"p1": "human", "p2": opponent}
                stats = DisplayManager().format_statistics(match(specs))
                text = web_text(response)
                for key, spec in specs.items():
                    expected = name_for(key, spec)
                    assert bare(names[key], key) == expected
                    label = f"{expected} ({key.upper()})"
                    assert label in stats and label in text
        finally:
            sessions.delete(game_id)


def test_ac7_ac8_ac11_cli_mixed_match_orders_prompt_and_trajectory(tmp_path, monkeypatch):
    monkeypatch.setattr("game.MAX_TURNS", 1)
    client = FakeGemini()
    path = tmp_path / "cli.jsonl"
    specs = {"p1": "bot:greedy", "p2": "gemini:v1"}
    runner = GameOrchestrator(
        generate_map(42),
        _build_seat("p1", specs["p1"], 42, False),
        ControllerAdapter("p2", GeminiV1Player(client=client)),
        trajectory_path=path,
        controller_specs=specs,
    )
    runner.run()
    start, *records = load_trajectory(path)
    assert start["controllers"] == specs
    steps = {r["player_id"]: r for r in records if r["type"] == "step"}
    assert set(steps) == {"p1", "p2"}
    assert steps["p1"]["orders"]
    assert not steps["p2"]["orders"]
    request = turn_request(client)
    assert "Greedy Bot (P1)" in request
    labels = {"p1": "Greedy Bot (P1)", "p2": llm_label("p2", specs["p2"], "Hydrogen")}
    for pid in specs:
        assert start["display_names"][pid] == labels[pid]
        assert labels[pid] in request
