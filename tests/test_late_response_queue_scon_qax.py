"""scon-qax: a late waiting response must not leave the sent orders queued.

Interface assumed by these tests
    Nothing new. The tests run the real `frontend/game.js` in Node (with a stub DOM,
    `fetch` and `WebSocket`) and drive the existing `GameController` through
    `addOrder(order)`, `submitTurn()` and `handleWebSocketMessage(message)`. They
    read `gameState.orders`, the `orders` field of each POSTed body and the
    `innerHTML` of the `#ordersList` element. The server messages are the ones the
    real server sends; its `waiting_for_opponent` response carries no turn number.

    Once the late response has been handled, the orders that were submitted are gone
    from the queue and orders queued after TURN_RESOLVED are still there. Whether
    they are removed on TURN_RESOLVED or on the late response is left to the coder.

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
const posted = [];
function fetch(url, options) {
    if (!(options && options.method === 'POST' && url.endsWith('/orders'))) {
        throw new Error(`unexpected request: ${url}`);
    }
    posted.push(JSON.parse(options.body).orders);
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

    const submissions = [];
    for (const [kind, payload] of steps) {
        if (kind === 'ws') {
            game.handleWebSocketMessage(payload);
        } else if (kind === 'queue') {
            game.addOrder({ ...payload });
        } else if (kind === 'submit') {
            submissions.push(game.submitTurn());
        } else if (kind === 'respond') {
            // Nothing to answer if the browser refused to submit; 'posted' shows that.
            const resolve = pending.shift();
            resolve?.({ ok: true, status: 200, statusText: 'OK', json: async () => payload });
        }
        await settle();
    }
    process.stdout.write(JSON.stringify({
        turn: game.gameState.turn,
        queued: game.gameState.orders,
        listed: String(element('ordersList').innerHTML),
        posted,
    }));
})().catch((error) => {
    console.error(error.stack);
    process.exit(1);
});
"""

SENT = {"type": "MOVE", "ships": 2, "from": "A", "to": "B"}
NEXT = {"type": "MOVE", "ships": 1, "from": "A", "to": "C"}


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


def queue(order):
    return ["queue", order]


SUBMIT = ["submit", None]


def late_response(turn):
    """TURN_RESOLVED arrives before the HTTP waiting response to our submission."""
    return [SUBMIT, ["ws", turn["resolved"]], ["respond", turn["waiting"]]]


def test_ac1_late_waiting_response_removes_the_sent_move_from_the_queue(match):
    first = match["turns"][0]

    after = run_browser(match, [queue(SENT), *late_response(first)])

    assert after["turn"] == 2
    assert after["posted"] == [[SENT]]
    assert after["queued"] == []
    assert "NO ORDERS QUEUED" in after["listed"], "the sent move is still listed"


def test_ac1_next_turn_submit_does_not_send_the_move_again(match):
    first = match["turns"][0]

    after = run_browser(match, [queue(SENT), *late_response(first), SUBMIT])

    assert after["posted"] == [[SENT], []]


@pytest.mark.parametrize("new_order", [NEXT, SENT], ids=["other-move", "same-move-again"])
def test_ac1_order_queued_after_the_turn_advanced_is_kept_and_sent_alone(match, new_order):
    first = match["turns"][0]
    steps = [
        queue(SENT),
        SUBMIT,
        ["ws", first["resolved"]],
        queue(new_order),
        ["respond", first["waiting"]],
    ]

    after = run_browser(match, steps)

    assert after["queued"] == [new_order]
    assert "NO ORDERS QUEUED" not in after["listed"]

    after = run_browser(match, [*steps, SUBMIT])

    assert after["posted"] == [[SENT], [new_order]]


def test_ac1_late_response_on_a_later_turn_does_not_resend_the_move(match):
    first, second = match["turns"]

    after = run_browser(
        match,
        [
            SUBMIT,
            ["respond", first["waiting"]],
            ["ws", first["resolved"]],
            queue(SENT),
            *late_response(second),
            SUBMIT,
        ],
    )

    assert after["turn"] == 3
    assert after["posted"] == [[], [SENT], []]
