"""scon-qax review r1-1: orders queued while waiting must survive TURN_RESOLVED.

The server messages here are hand-written.
"""

import json
import shutil
import subprocess
from pathlib import Path

GAME_JS = Path(__file__).resolve().parent.parent / "frontend" / "game.js"

HARNESS = r"""
const vm = require('vm');
const source = require('fs').readFileSync(0, 'utf8');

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
const context = vm.createContext({
    window: { location, history: { pushState() {} }, addEventListener() {} },
    document, URL, URLSearchParams, navigator: {},
    fetch: async () => ({ ok: true, json: async () =>
        ({ accepted: true, status: 'waiting_for_opponent', errors: [] }) }),
    console: { log() {}, warn() {}, error() {} },
    requestAnimationFrame() {}, setTimeout() {}, setInterval() {},
});
vm.runInContext(source + '\n;globalThis.GameController = GameController;', context);

const state = (turn) => ({
    turn, phase: 'AWAITING_ORDERS', fleets: [],
    stars: ['A', 'B', 'C'].map((id, x) => ({
        id, name: id, x, y: 0, owner: id === 'A' ? 'p1' : null, ships: 4, baseRU: 1,
    })),
});

(async () => {
    const game = new context.GameController();
    context.game = game;
    game.gameId = 'g';
    game.token = 't';
    game.handleWebSocketMessage({ type: 'CONNECTED', playerId: 'p1', turn: 1, state: state(1) });

    game.handleCommand('MOVE 2 FROM A TO B');
    await game.submitTurn();  // waiting response arrives normally
    game.handleCommand('MOVE 1 FROM A TO C');  // typed while waiting for the opponent
    game.handleWebSocketMessage({ type: 'TURN_RESOLVED', turn: 2, state: state(2) });

    process.stdout.write(JSON.stringify(game.gameState.orders));
})().catch((error) => { console.error(error.stack); process.exit(1); });
"""


def test_order_queued_while_waiting_survives_turn_resolved():
    node = shutil.which("node")
    assert node, "node is required to run frontend/game.js"
    result = subprocess.run(
        [node, "-e", HARNESS],
        input=GAME_JS.read_text(encoding="utf-8"),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [{"type": "MOVE", "ships": 1, "from": "A", "to": "C"}]
