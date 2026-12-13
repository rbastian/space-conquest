"""scon-p0i: a delayed submit response must not disable the next turn's submit button.

Interface assumed by these tests
    Nothing new. The tests run the real `frontend/game.js` in Node (with a stub DOM,
    `fetch` and `WebSocket`) and drive the existing `GameController` through
    `submitTurn()` and `handleWebSocketMessage(message)`. They read
    `gameState.turn`, `gameState.phase`, `gameState.submitted` and the `disabled`
    property of the `#submitTurn` element. The server messages are the ones the real
    server sends; its `waiting_for_opponent` response carries no turn number.

Requires `node` on PATH.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.server.main import app

GAME_JS = Path(__file__).resolve().parent.parent / "frontend" / "game.js"

HARNESS = r"""
const fs = require('fs');
const vm = require('vm');

const { source, gameId, token, steps } = JSON.parse(fs.readFileSync(0, 'utf8'));

// A stand-in for any DOM object: unknown properties are callable stand-ins too.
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

const elements = {};
const element = (id) => (elements[id] ??= stub());
const document = {
    getElementById: element,
    querySelector: element,
    querySelectorAll: () => [],
    createElement: stub,
    createTextNode: stub,
    addEventListener() {},
};
const location = {
    search: '', origin: 'http://test', host: 'test', protocol: 'http:',
    href: 'http://test/',
};
const window = { location, history: { pushState() {} }, addEventListener() {} };

// Order submissions stay pending until a 'respond' step delivers the response.
const pending = [];
let posts = 0;
function fetch(url, options) {
    if (!(options && options.method === 'POST' && url.endsWith('/orders'))) {
        throw new Error(`unexpected request: ${url}`);
    }
    posts += 1;
    return new Promise((resolve) => pending.push(resolve));
}

const context = vm.createContext({
    window, document, fetch, URL, URLSearchParams,
    console: { log() {}, warn() {}, error() {} },
    requestAnimationFrame() {}, setTimeout() {}, setInterval() {},
    WebSocket: function () { return {}; },
    navigator: {},
});
vm.runInContext(source + '\n;globalThis.GameController = GameController;', context);

const settle = () => new Promise((resolve) => setImmediate(resolve));

(async () => {
    const game = new context.GameController();
    context.game = game;
    game.gameId = gameId;
    game.token = token;

    const snapshots = [];
    const submissions = [];
    for (const [kind, payload] of steps) {
        if (kind === 'ws') {
            game.handleWebSocketMessage(payload);
        } else if (kind === 'submit') {
            submissions.push(game.submitTurn());
        } else if (kind === 'respond') {
            // Nothing to answer if the browser refused to submit; 'posts' shows that.
            const resolve = pending.shift();
            resolve?.({ ok: true, status: 200, statusText: 'OK', json: async () => payload });
        } else if (kind === 'snapshot') {
            snapshots.push({
                turn: game.gameState.turn,
                phase: game.gameState.phase,
                submitted: game.gameState.submitted,
                buttonDisabled: element('submitTurn').disabled,
                posts,
            });
        }
        await settle();
    }
    process.stdout.write(JSON.stringify(snapshots));
})().catch((error) => {
    console.error(error.stack);
    process.exit(1);
});
"""


@pytest.fixture(scope="module")
def match():
    """What the real server sends p1 over two turns in which p2 submits last."""
    with TestClient(app) as client:
        created = client.post("/api/games", json={"seed": 42}).json()
        game_id = created["game_id"]
        p1 = created["seats"]["p1"]["token"]
        p2 = created["seats"]["p2"]["token"]

        def submit(token):
            response = client.post(
                f"/api/games/{game_id}/orders", json={"token": token, "orders": []}
            )
            assert response.status_code == 200, response.text
            return response.json()

        turns = []
        with client.websocket_connect(f"/ws/games/{game_id}?token={p1}") as socket:
            connected = socket.receive_json()
            for _ in range(2):
                waiting = submit(p1)
                assert waiting["status"] == "waiting_for_opponent"
                submit(p2)
                resolved = socket.receive_json()
                assert resolved["type"] == "TURN_RESOLVED"
                turns.append({"waiting": waiting, "resolved": resolved})

    assert [t["resolved"]["turn"] for t in turns] == [2, 3]
    return {"gameId": game_id, "token": p1, "connected": connected, "turns": turns}


def run_browser(match, steps):
    node = shutil.which("node")
    assert node, "node is required to run frontend/game.js"
    scenario = {
        "source": GAME_JS.read_text(encoding="utf-8"),
        "gameId": match["gameId"],
        "token": match["token"],
        "steps": [["ws", match["connected"]], *steps],
    }
    result = subprocess.run(
        [node, "-e", HARNESS],
        input=json.dumps(scenario),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def late_response(turn):
    """TURN_RESOLVED arrives before the HTTP waiting response to our submission."""
    return [["submit", None], ["ws", turn["resolved"]], ["respond", turn["waiting"]]]


def prompt_response(turn):
    """The HTTP waiting response arrives before the opponent submits."""
    return [["submit", None], ["respond", turn["waiting"]]]


SNAPSHOT = ["snapshot", None]


def assert_open_for_orders(snapshot, turn):
    assert snapshot["turn"] == turn
    assert snapshot["phase"] == "AWAITING_ORDERS"
    assert snapshot["submitted"] is False
    assert snapshot["buttonDisabled"] is False


def assert_waiting(snapshot, turn):
    assert snapshot["turn"] == turn
    assert snapshot["phase"] == "WAITING_FOR_OPPONENT"
    assert snapshot["submitted"] is True
    assert snapshot["buttonDisabled"] is True


def test_ac1_late_waiting_response_leaves_turn_2_submit_enabled(match):
    first = match["turns"][0]

    [after] = run_browser(match, [*late_response(first), SNAPSHOT])

    assert_open_for_orders(after, turn=2)


def test_ac1_turn_2_orders_can_be_submitted_after_a_late_response(match):
    first, second = match["turns"]

    [after] = run_browser(match, [*late_response(first), *prompt_response(second), SNAPSHOT])

    assert after["posts"] == 2, "the turn 2 submission never reached the server"
    assert_waiting(after, turn=2)


def test_ac1_late_waiting_response_on_a_later_turn_leaves_submit_enabled(match):
    first, second = match["turns"]

    [after] = run_browser(
        match,
        [*prompt_response(first), ["ws", first["resolved"]], *late_response(second), SNAPSHOT],
    )

    assert_open_for_orders(after, turn=3)


def test_ac1_prompt_waiting_response_still_disables_submit_on_every_turn(match):
    """Only the late response changes: an on-time one must still lock the turn."""
    first, second = match["turns"]

    turn_1, turn_2_open, turn_2 = run_browser(
        match,
        [
            *prompt_response(first),
            SNAPSHOT,
            ["ws", first["resolved"]],
            SNAPSHOT,
            *prompt_response(second),
            SNAPSHOT,
        ],
    )

    assert_waiting(turn_1, turn=1)
    assert_open_for_orders(turn_2_open, turn=2)
    assert_waiting(turn_2, turn=2)
