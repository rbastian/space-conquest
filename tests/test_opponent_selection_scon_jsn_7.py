"""Acceptance tests for scon-jsn.7: opponent selection in game.py and the web UI.

Interface assumed by these tests
--------------------------------
game.py
- Keeps ``main()`` (reads ``sys.argv``) and ``GameOrchestrator`` with its
  ``players`` dict keyed "p1"/"p2", ``game``, ``use_tui`` and ``run()``.
- A human seat is a ``HumanPlayer`` (``TUIPlayer`` with ``--tui``). Any other
  seat is an adapter with ``get_orders(game)``; its class name is left open.
- Controllers are built through ``src.players.registry``, so a controller added
  with ``register_controller`` can be named by ``--p1`` / ``--p2``.
- An unknown spec exits non-zero, names the spec, and starts no game.
- "Turn cap": a match between two automated seats that nobody wins stops by
  itself, after at most 150 turns (``GameEnv``'s default ``max_turns``). No new
  command-line flag sets it.

Server
- ``GET /api/opponents`` returns a bare JSON list, in the order the bead gives.
- ``POST /api/games`` takes ``opponent`` and returns it as ``opponent``.
- A rejected opponent is HTTP 400, creates no session, and its ``detail`` names
  the spec (unknown spec) or ``ANTHROPIC_API_KEY`` (claude without a key).
- The controller object is ``session.seats["p2"].controller``.

Frontend (run in Node with a fake DOM)
- The options of ``#opponent-select`` are filled from ``GET /api/opponents`` by
  the time the New Game modal has opened; each option's value is the id.
- Clicking ``#startGameBtn`` sends the select's value as ``opponent``.

Criterion 5 is a LOOK criterion. Criterion 7 is the gate. Both have no test here.

The frontend tests require ``node`` on PATH.
"""

import json
import os
import shutil
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import game as game_cli
from src.env.observation import PlayerObservation
from src.interface.human_player import HumanPlayer
from src.interface.tui_player import TUIPlayer
from src.players import registry
from src.players.bots import GreedyExpansionBot
from src.server.main import app, sessions
from src.server.session import GameSession
from src.utils.serialization import load_game

ROOT = Path(__file__).resolve().parent.parent
GAME_PY = ROOT / "game.py"
GAME_JS = ROOT / "frontend" / "game.js"
INDEX_HTML = ROOT / "frontend" / "index.html"

MAX_TURNS = 150
AUTOMATED_SPECS = ["bot:passive", "bot:greedy", "claude:v0", "claude:v1", "claude:v1:haiku"]


# ============================================
# FIXTURES AND HELPERS
# ============================================


class Spy:
    """Registered controller that records its lifecycle calls and never moves."""

    def __init__(self):
        self.calls: list[tuple] = []

    def reset(self, player_id: str, seed: int | None = None) -> None:
        self.calls.append(("reset", player_id, seed))

    def get_orders(self, obs: PlayerObservation) -> list:
        self.calls.append(("get_orders", obs))
        if len(self.calls) > 2000:
            raise KeyboardInterrupt  # no turn cap: end the run instead of hanging
        return []

    @property
    def resets(self) -> list[tuple]:
        return [c[1:] for c in self.calls if c[0] == "reset"]

    @property
    def observations(self) -> list[PlayerObservation]:
        return [c[1] for c in self.calls if c[0] == "get_orders"]


@pytest.fixture
def spies(monkeypatch):
    """Register the spec "spy:<name>"; returns every Spy built, keyed by spec."""
    monkeypatch.setattr(registry, "_REGISTRY", dict(registry._REGISTRY))
    built: dict[str, Spy] = {}

    def build(spec: str, _seed: int) -> Spy:
        built[spec] = Spy()
        return built[spec]

    registry.register_controller("spy", build)
    return built


@pytest.fixture
def started(monkeypatch):
    """Stub the turn loop and collect every orchestrator that main() starts."""
    runners = []

    def fake_run(self):
        runners.append(self)
        return self.game

    monkeypatch.setattr(game_cli.GameOrchestrator, "run", fake_run)
    return runners


@pytest.fixture
def no_stdin(monkeypatch):
    def forbidden(*args):
        pytest.fail(f"blocked on input({args!r})")

    monkeypatch.setattr("builtins.input", forbidden)


def run_main(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["game.py", *args])
    game_cli.main()


def run_cli(*args):
    return subprocess.run(
        [sys.executable, str(GAME_PY), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
        env={**os.environ, "ANTHROPIC_API_KEY": ""},
    )


@pytest.fixture
def client():
    sessions.sessions.clear()
    with TestClient(app) as test_client:
        yield test_client
    sessions.sessions.clear()


@pytest.fixture
def no_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


@pytest.fixture
def with_key(monkeypatch):
    # Building a client is offline; no test here lets a Claude player take a turn.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")


def opponent_list(has_key: bool) -> list[dict]:
    return [
        {"id": "human", "label": "Human (Share Join Link)", "available": True},
        {"id": "bot:greedy", "label": "Bot: Greedy Expansion", "available": True},
        {"id": "bot:passive", "label": "Bot: Passive", "available": True},
        {"id": "claude:v1", "label": "Claude AI (v1 Tactical)", "available": has_key},
        {
            "id": "claude:v1:lessons",
            "label": "Claude AI (v1 Tactical + Lessons)",
            "available": has_key,
        },
        {"id": "claude:v0", "label": "Claude AI (v0 Minimalist)", "available": has_key},
    ]


def create(client, **body) -> dict:
    response = client.post("/api/games", json={"seed": 42, **body})
    assert response.status_code == 200, response.text
    return response.json()


def session_of(created) -> GameSession:
    session = sessions.get(created["game_id"])
    assert session is not None
    return session


def submit(client, created, seat="p1", orders=None) -> dict:
    response = client.post(
        f"/api/games/{created['game_id']}/orders",
        json={"token": created["seats"][seat]["token"], "orders": orders or []},
    )
    assert response.status_code == 200, response.text
    return response.json()


# ============================================
# CRITERION 1: game.py --p1 / --p2
# ============================================


def test_criterion_1_bot_match_seed_42_runs_to_the_end_without_stdin(tmp_path):
    out = tmp_path / "final.json"

    result = run_cli(
        "--p1", "bot:greedy", "--p2", "bot:passive", "--seed", "42", "--save", str(out)
    )

    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    assert "Press Enter" not in result.stdout
    assert "Error getting orders" not in result.stdout
    final = load_game(str(out))
    assert final.seed == 42
    assert final.winner == "p1"


def test_criterion_1_unwinnable_bot_match_stops_at_the_turn_cap(
    monkeypatch, spies, no_stdin, tmp_path
):
    out = tmp_path / "final.json"

    run_main(monkeypatch, "--p1", "spy:a", "--p2", "spy:b", "--save", str(out))

    for spy in spies.values():
        assert 1 <= len(spy.observations) <= MAX_TURNS
    assert load_game(str(out)).winner is None


def test_criterion_1_controllers_are_reset_once_then_given_their_own_observation(
    monkeypatch, spies, no_stdin
):
    run_main(monkeypatch, "--p1", "spy:a", "--p2", "spy:b", "--seed", "7")

    for spec, player_id in (("spy:a", "p1"), ("spy:b", "p2")):
        spy = spies[spec]
        assert spy.resets == [(player_id, 7)]
        assert spy.calls[0][0] == "reset"
        first, second = spy.observations[:2]
        assert isinstance(first, PlayerObservation)
        assert first.player_id == player_id
        assert second.turn == first.turn + 1


def test_criterion_1_p1_and_p2_default_to_human(monkeypatch, started):
    run_main(monkeypatch, "--p1", "human")
    run_main(monkeypatch, "--p2", "human")

    for runner in started:
        assert [type(runner.players[p]) for p in ("p1", "p2")] == [HumanPlayer, HumanPlayer]
    assert len(started) == 2


def test_criterion_1_help_offers_p1_and_p2():
    result = run_cli("--help")

    assert result.returncode == 0, result.stderr
    assert "--p1" in result.stdout
    assert "--p2" in result.stdout


@pytest.mark.parametrize("seat", ["--p1", "--p2"])
def test_criterion_1_unknown_spec_exits_nonzero_and_names_it(monkeypatch, capsys, started, seat):
    with pytest.raises(SystemExit) as exit_info:
        run_main(monkeypatch, seat, "bot:nosuch")

    assert exit_info.value.code not in (0, None)
    captured = capsys.readouterr()
    output = captured.out + captured.err + str(exit_info.value.code)
    assert "bot:nosuch" in output
    assert "unrecognized arguments" not in output
    assert started == []


@pytest.mark.parametrize(
    ("p1", "p2"),
    [("bot:greedy", "bot:passive"), ("claude:v0", "claude:v1"), ("bot:passive", "bot:passive")],
)
def test_criterion_1_tui_with_two_automated_seats_exits_nonzero(
    monkeypatch, capsys, started, with_key, p1, p2
):
    with pytest.raises(SystemExit) as exit_info:
        run_main(monkeypatch, "--tui", "--p1", p1, "--p2", p2)

    assert exit_info.value.code not in (0, None)
    captured = capsys.readouterr()
    output = captured.out + captured.err + str(exit_info.value.code)
    assert "tui" in output.lower()
    assert "unrecognized arguments" not in output
    assert "Traceback" not in output
    assert started == []


@pytest.mark.parametrize(("human", "bot"), [("p1", "p2"), ("p2", "p1")])
def test_criterion_1_tui_with_one_human_seats_tui_player_and_the_controller(
    monkeypatch, started, spies, human, bot
):
    run_main(monkeypatch, "--tui", f"--{bot}", "spy:a")

    (runner,) = started
    assert type(runner.players[human]) is TUIPlayer
    assert runner.players[human].player_id == human
    assert not isinstance(runner.players[bot], (TUIPlayer, HumanPlayer))
    assert runner.use_tui is True
    assert runner.players[bot].get_orders(runner.game) == []
    assert spies["spy:a"].observations[-1].player_id == bot


# ============================================
# CRITERION 2: GET /api/opponents
# ============================================


def test_criterion_2_claude_is_unavailable_without_a_key(client, no_key):
    response = client.get("/api/opponents")

    assert response.status_code == 200, response.text
    assert response.json() == opponent_list(False)


@pytest.mark.parametrize("blank", ["", "   "])
def test_criterion_2_a_blank_key_counts_as_unset(client, monkeypatch, blank):
    monkeypatch.setenv("ANTHROPIC_API_KEY", blank)

    assert client.get("/api/opponents").json() == opponent_list(False)


def test_criterion_2_claude_is_available_with_a_key(client, with_key):
    response = client.get("/api/opponents")

    assert response.status_code == 200, response.text
    assert response.json() == opponent_list(True)


def test_criterion_2_listing_and_bot_games_never_load_anthropic():
    code = (
        "import sys\n"
        "from fastapi.testclient import TestClient\n"
        "from src.server.main import app\n"
        "assert 'anthropic' not in sys.modules, 'loaded at import'\n"
        "client = TestClient(app)\n"
        "assert client.get('/api/opponents').status_code == 200\n"
        "for opponent in ('human', 'bot:greedy', 'bot:passive'):\n"
        "    r = client.post('/api/games', json={'seed': 42, 'opponent': opponent})\n"
        "    assert r.status_code == 200, r.text\n"
        "    assert r.json()['opponent'] == opponent\n"
        "assert 'anthropic' not in sys.modules, 'loaded without a claude opponent'\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr


# ============================================
# CRITERION 3: POST /api/games with an automated opponent
# ============================================


def test_criterion_3_one_submit_against_greedy_advances_to_turn_2(client, monkeypatch):
    bot_orders = []
    real_get_orders = GreedyExpansionBot.get_orders

    def recording(self, obs):
        orders = real_get_orders(self, obs)
        bot_orders.append((obs.player_id, obs.turn, orders))
        return orders

    monkeypatch.setattr(GreedyExpansionBot, "get_orders", recording)
    created = create(client, opponent="bot:greedy")
    assert created["opponent"] == "bot:greedy"

    first = submit(client, created)

    assert first["status"] == "turn_resolved"
    assert first["turn"] == 2
    assert [(player, turn) for player, turn, _ in bot_orders] == [("p2", 1)]

    second = submit(client, created)

    assert second["status"] == "turn_resolved"
    assert second["turn"] == 3
    assert [(player, turn) for player, turn, _ in bot_orders] == [("p2", 1), ("p2", 2)]
    assert any(orders for _, _, orders in bot_orders), "the bot never moved"


def test_criterion_3_controller_is_reset_for_p2_and_asked_on_submit(client, spies):
    created = create(client, opponent="spy:web")
    session = session_of(created)
    spy = spies["spy:web"]
    assert session.seats["p1"].controller is None
    assert session.seats["p2"].controller is spy
    assert spy.resets == [("p2", session.game.seed)]
    assert spy.observations == []

    submit(client, created)

    (obs,) = spy.observations
    assert (obs.player_id, obs.turn) == ("p2", 1)


@pytest.mark.parametrize("opponent", ["bot:passive", "bot:greedy"])
def test_criterion_3_registered_bot_is_accepted(client, no_key, opponent):
    created = create(client, opponent=opponent)

    assert created["opponent"] == opponent
    assert submit(client, created)["turn"] == 2


@pytest.mark.parametrize(
    ("opponent", "class_name"),
    [
        ("claude:v0", "ClaudeV0Player"),
        ("claude:v1", "ClaudeV1Player"),
        ("claude:v1:haiku", "ClaudeV1Player"),
    ],
)
def test_criterion_3_claude_with_a_key_seats_the_claude_player(
    client, with_key, opponent, class_name
):
    created = create(client, opponent=opponent)

    assert created["opponent"] == opponent
    session = session_of(created)
    assert type(session.seats["p2"].controller).__name__ == class_name


@pytest.mark.parametrize("opponent", ["bot:nosuch", "bot:greedy:extra", "claude:v9", ""])
def test_criterion_3_invalid_spec_is_400(client, with_key, opponent):
    response = client.post("/api/games", json={"seed": 42, "opponent": opponent})

    assert response.status_code == 400, response.text
    assert opponent in response.json()["detail"]
    assert sessions.sessions == {}


@pytest.mark.parametrize("key", [None, "", "  "], ids=["unset", "empty", "blank"])
@pytest.mark.parametrize("opponent", ["claude:v0", "claude:v1", "claude:v1:haiku"])
def test_criterion_3_claude_without_a_key_is_400(client, monkeypatch, opponent, key):
    if key is None:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    else:
        monkeypatch.setenv("ANTHROPIC_API_KEY", key)

    response = client.post("/api/games", json={"seed": 42, "opponent": opponent})

    assert response.status_code == 400, response.text
    assert "ANTHROPIC_API_KEY" in response.json()["detail"]
    assert sessions.sessions == {}


# ============================================
# CRITERION 4: the default human opponent is unchanged
# (tests/test_server.py covers tokens and WebSockets)
# ============================================


@pytest.mark.parametrize("body", [{}, {"opponent": "human"}], ids=["default", "explicit"])
def test_criterion_4_human_opponent_waits_for_the_second_seat(client, body):
    created = create(client, **body)

    assert created["opponent"] == "human"
    session = session_of(created)
    assert [session.seats[s].controller for s in ("p1", "p2")] == [None, None]
    assert submit(client, created, "p1")["status"] == "waiting_for_opponent"
    resolved = submit(client, created, "p2")
    assert (resolved["status"], resolved["turn"]) == ("turn_resolved", 2)


# ============================================
# CRITERION 6: any registered spec in either seat of game.py
# ============================================


@pytest.mark.parametrize("spec", AUTOMATED_SPECS)
@pytest.mark.parametrize(("seat", "other"), [("p1", "p2"), ("p2", "p1")])
def test_criterion_6_human_versus_any_registered_spec(
    monkeypatch, started, with_key, seat, other, spec
):
    run_main(monkeypatch, f"--{seat}", spec)

    (runner,) = started
    assert type(runner.players[other]) is HumanPlayer
    assert not isinstance(runner.players[seat], (HumanPlayer, TUIPlayer))
    assert callable(runner.players[seat].get_orders)


@pytest.mark.parametrize("p1", AUTOMATED_SPECS)
@pytest.mark.parametrize("p2", AUTOMATED_SPECS)
def test_criterion_6_any_two_registered_specs(monkeypatch, started, with_key, p1, p2):
    run_main(monkeypatch, "--p1", p1, "--p2", p2)

    (runner,) = started
    for player in runner.players.values():
        assert not isinstance(player, (HumanPlayer, TUIPlayer))


# ============================================
# DESIGN SECTION 3: the New Game modal
# ============================================


class ModalParser(HTMLParser):
    """Record whether #opponent-select is a <select> inside #configModal."""

    VOID = {"input", "br", "hr", "img", "meta", "link"}

    def __init__(self):
        super().__init__()
        self.stack: list[str | None] = []
        self.found: list[tuple[str, bool]] = []
        self.modal_text = ""

    def handle_starttag(self, tag, attrs):
        ident = dict(attrs).get("id")
        if ident == "opponent-select":
            self.found.append((tag, "configModal" in self.stack))
        if tag not in self.VOID:
            self.stack.append(ident)

    def handle_endtag(self, tag):
        if tag not in self.VOID and self.stack:
            self.stack.pop()

    def handle_data(self, data):
        if "configModal" in self.stack:
            self.modal_text += data


def test_design_3_modal_has_a_labelled_opponent_select():
    parser = ModalParser()
    parser.feed(INDEX_HTML.read_text(encoding="utf-8"))

    assert parser.found == [("select", True)]
    assert "OPPONENT" in [line.strip() for line in parser.modal_text.splitlines()]


HARNESS = r"""
const fs = require('fs');
const vm = require('vm');

const { source, opponents, state, choose } = JSON.parse(fs.readFileSync(0, 'utf8'));

// A stand-in for anything else: unknown properties are callable stand-ins too.
function stub() {
    const store = {};
    return new Proxy(function () {}, {
        get(_, key) {
            if (key === Symbol.toPrimitive) return () => 0;
            if (key === 'then') return undefined;
            if (!(key in store)) store[key] = stub();
            return store[key];
        },
        set(_, key, value) { store[key] = value; return true; },
        apply() { return stub(); },
    });
}

function fakeElement(tag = 'div', classes = []) {
    const classSet = new Set(classes);
    let html = '';
    const node = {
        tagName: tag.toUpperCase(),
        children: [],
        listeners: {},
        dataset: {},
        style: {},
        value: '',
        classList: {
            add: (...c) => c.forEach((x) => classSet.add(x)),
            remove: (...c) => c.forEach((x) => classSet.delete(x)),
            contains: (c) => classSet.has(c),
            toggle: (c, on = !classSet.has(c)) => (on ? classSet.add(c) : classSet.delete(c)),
        },
        get innerHTML() { return html; },
        set innerHTML(v) { html = String(v); this.children = []; },
        get options() { return this.children; },
        appendChild(child) { this.children.push(child); return child; },
        append(...items) { this.children.push(...items); },
        add(child) { this.children.push(child); },
        replaceChildren(...items) { html = ''; this.children = items; },
        insertAdjacentHTML(_, v) { html += v; },
        setAttribute(k, v) { this[k] = k === 'disabled' ? true : v; },
        removeAttribute(k) { delete this[k]; },
        addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); },
    };
    return new Proxy(node, {
        get(target, key, receiver) {
            if (key in target) return Reflect.get(target, key, receiver);
            if (key === 'then' || typeof key === 'symbol') return undefined;
            return (target[key] = stub());
        },
    });
}

const elements = {};
const element = (id) => (elements[id] ??= fakeElement(
    id === 'opponent-select' ? 'select' : 'div',
    id === 'inviteBanner' ? ['hidden'] : [],
));
const document = {
    getElementById: element,
    querySelector: (s) => element(s.replace(/^#/, '')),
    querySelectorAll: () => [],
    createElement: (tag) => fakeElement(tag),
    createDocumentFragment: () => fakeElement('fragment'),
    createTextNode: (text) => ({ textContent: text, children: [] }),
    addEventListener() {},
};
function Option(text = '', value = text) {
    const option = fakeElement('option');
    option.textContent = text;
    option.value = value;
    return option;
}
const location = {
    search: '', origin: 'http://test', host: 'test', protocol: 'http:',
    href: 'http://test/', toString() { return this.href; },
};
const window = { location, history: { pushState() {} }, addEventListener() {} };

const requests = [];
const reply = (body) => Promise.resolve({
    ok: true, status: 200, statusText: 'OK', json: async () => body,
});
function fetch(url, options = {}) {
    const method = options.method || 'GET';
    const path = new URL(url, 'http://test').pathname;
    requests.push({ method, path, body: options.body ? JSON.parse(options.body) : null });
    if (method === 'GET' && path === '/api/opponents') return reply(opponents);
    if (method === 'POST' && path === '/api/games') {
        return reply({
            game_id: 'game-test', seed: 42, opponent: JSON.parse(options.body).opponent,
            seats: {
                p1: { token: 't1', join_url: 'http://test/?game=game-test&token=t1' },
                p2: { token: 't2', join_url: 'http://test/?game=game-test&token=t2' },
            },
        });
    }
    if (method === 'GET' && path === '/api/games/game-test/state') return reply(state);
    return Promise.reject(new Error(`unexpected request: ${method} ${path}`));
}

const context = vm.createContext({
    window, document, fetch, URL, URLSearchParams, Option,
    console: { log() {}, warn() {}, error() {} },
    requestAnimationFrame() {}, setTimeout() {}, setInterval() {},
    WebSocket: function () { return {}; },
    navigator: {},
});
vm.runInContext(source + '\n;globalThis.GameController = GameController;', context);

const settle = async () => {
    for (let i = 0; i < 20; i++) await new Promise((resolve) => setImmediate(resolve));
};

function readOptions(select) {
    const found = [];
    const walk = (node) => {
        if (node.tagName === 'OPTION') {
            found.push({
                value: String(node.value),
                label: ['textContent', 'text', 'label', 'innerHTML']
                    .map((k) => node[k]).find((v) => typeof v === 'string' && v) ?? '',
                disabled: node.disabled === true,
            });
            return;
        }
        for (const [, attrs, label] of String(node.innerHTML ?? '')
            .matchAll(/<option([^>]*)>([\s\S]*?)<\/option>/g)) {
            found.push({
                value: /value\s*=\s*["']([^"']*)["']/.exec(attrs)?.[1] ?? label,
                label,
                disabled: /(^|\s)disabled(\s|=|$)/.test(attrs),
            });
        }
        (node.children ?? []).forEach(walk);
    };
    walk(select);
    return found;
}

(async () => {
    const game = new context.GameController();
    await settle();
    const lines = [];
    game.addTerminalLine = (text) => lines.push(String(text));
    const options = readOptions(element('opponent-select'));

    if (choose) {
        element('opponent-select').value = choose;
        for (const fn of element('startGameBtn').listeners.click ?? []) await fn({});
        await settle();
    }
    process.stdout.write(JSON.stringify({
        options,
        requests,
        lines,
        bannerShown: !element('inviteBanner').classList.contains('hidden'),
    }));
})().catch((error) => {
    console.error(error.stack);
    process.exit(1);
});
"""


def run_browser(has_key=False, choose=None) -> dict:
    node = shutil.which("node")
    assert node, "node is required to run frontend/game.js"
    with TestClient(app) as client:
        created = client.post("/api/games", json={"seed": 42}).json()
        state = client.get(
            f"/api/games/{created['game_id']}/state",
            params={"token": created["seats"]["p1"]["token"]},
        ).json()
    sessions.sessions.clear()
    result = subprocess.run(
        [node, "-e", HARNESS],
        input=json.dumps(
            {
                "source": GAME_JS.read_text(encoding="utf-8"),
                "opponents": opponent_list(has_key),
                "state": state,
                "choose": choose,
            }
        ),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("has_key", [False, True], ids=["no-key", "key"])
def test_design_3_select_is_filled_and_unavailable_options_are_disabled(has_key):
    options = run_browser(has_key=has_key)["options"]

    expected = opponent_list(has_key)
    assert [o["value"] for o in options] == [e["id"] for e in expected]
    for option, entry in zip(options, expected, strict=True):
        assert entry["label"] in option["label"]
        assert option["disabled"] is not entry["available"]
        needs_key = "(requires ANTHROPIC_API_KEY)" in option["label"]
        assert needs_key is not entry["available"]


def created_game_body(result: dict) -> dict:
    (body,) = [
        r["body"] for r in result["requests"] if (r["method"], r["path"]) == ("POST", "/api/games")
    ]
    return body


def test_design_3_bot_opponent_is_sent_and_no_join_link_is_shown():
    result = run_browser(choose="bot:greedy")

    assert created_game_body(result)["opponent"] == "bot:greedy"
    assert not [line for line in result["lines"] if "JOIN LINK" in line]
    assert result["bannerShown"] is False
    assert "/api/games/game-test/state" in [r["path"] for r in result["requests"]]


def test_design_3_human_opponent_still_shows_the_join_link():
    result = run_browser(choose="human")

    assert created_game_body(result)["opponent"] == "human"
    assert [line for line in result["lines"] if "SHARE P2 JOIN LINK" in line]
    assert result["bannerShown"] is True
