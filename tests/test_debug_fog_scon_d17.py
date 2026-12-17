"""Tests for scon-d17: a player's debug preference must not reveal the hidden map.

Interface assumed by these tests
--------------------------------
No new names. The existing endpoints are driven with `debug=true`, which is what
the browser sends for `?debug=true` and `?fog=false`:

- `GET /api/games/{id}/state?token=&debug=true`
- `WebSocket /ws/games/{id}?token=&debug=true` (CONNECTED and TURN_RESOLVED)

The server may either ignore `debug` (answer with the seat's normal fogged view)
or refuse the request (HTTP 4xx, or closing the socket on connect). Note that
`tests/test_server.py` already connects a socket with `debug=true` and expects
it to be accepted.

Acceptance criteria
- 1: tested here, for both seats and for enemy stars and fleets.
- 2: `tests/test_review_scon_3r6_3_r1_1.py`, copied from the bead.
- 3: the gate itself (`uv run ruff check && uv run pytest -q`).
"""

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from src.models.fleet import Fleet
from src.server.main import app, sessions

SEATS = ("p1", "p2")
OTHER = {"p1": "p2", "p2": "p1"}


@pytest.fixture
def client():
    sessions.sessions.clear()
    with TestClient(app) as test_client:
        yield test_client
    sessions.sessions.clear()


def new_game(client):
    """Create a seed-42 game with one long-haul fleet per seat already in flight."""
    created = client.post("/api/games", json={"seed": 42}).json()
    game_id = created["game_id"]
    tokens = {seat: created["seats"][seat]["token"] for seat in SEATS}
    session = sessions.get(game_id)
    assert session is not None
    game = session.game
    # Calm enough dice: the shared stream under which both fleets survive (scon-ar5).
    assert game.rng is not None
    game.seat_rng = dict.fromkeys(SEATS, game.rng)
    for seat in SEATS:
        game.fleets.append(
            Fleet(
                id=f"hidden-{seat}",
                owner=seat,
                ships=3,
                origin=game.players[seat].home_star,
                dest=game.players[OTHER[seat]].home_star,
                dist_remaining=6,
                rationale="attack",
            )
        )
    return game_id, tokens


def submit_both(client, game_id, tokens):
    for seat in SEATS:
        response = client.post(
            f"/api/games/{game_id}/orders", json={"token": tokens[seat], "orders": []}
        )
        assert response.status_code == 200


def assert_hides_opponent(game_id, seat, state):
    """`state` shows nothing of the opponent's unvisited home or fleets."""
    session = sessions.get(game_id)
    assert session is not None
    enemy_home = session.game.players[OTHER[seat]].home_star
    star = next(s for s in state["stars"] if s["id"] == enemy_home)
    assert (star["owner"], star["ships"], star["baseRU"], star["isHome"]) == (None, 0, 0, False)
    assert [f["id"] for f in state["fleets"]] == [f"hidden-{seat}"]
    assert [f["id"] for f in state["yourFleets"]] == [f"hidden-{seat}"]
    assert all(s["owner"] != OTHER[seat] for s in state["stars"] + state["yourStars"])


@pytest.mark.parametrize("seat", SEATS)
def test_ac1_http_state_with_debug_hides_the_opponents_map(client, seat):
    game_id, tokens = new_game(client)
    url = f"/api/games/{game_id}/state"
    normal = client.get(url, params={"token": tokens[seat]}).json()

    response = client.get(url, params={"token": tokens[seat], "debug": "true"})

    if response.status_code != 200:
        assert 400 <= response.status_code < 500
        return
    assert_hides_opponent(game_id, seat, response.json()["state"])
    assert response.json()["state"] == normal["state"]


@pytest.mark.parametrize("seat", SEATS)
def test_ac1_socket_with_debug_hides_the_opponents_map_for_the_whole_connection(client, seat):
    game_id, tokens = new_game(client)
    url = f"/ws/games/{game_id}?token={tokens[seat]}&debug=true"
    try:
        connection = client.websocket_connect(url)
        socket = connection.__enter__()
        connected = socket.receive_json()
    except WebSocketDisconnect:
        return  # refusing the debug connection also keeps the map private

    try:
        assert connected["type"] == "CONNECTED"
        assert_hides_opponent(game_id, seat, connected["state"])
        # two turns: the preference must not take effect later on the same socket
        for turn in (2, 3):
            submit_both(client, game_id, tokens)
            message = socket.receive_json()
            while message["type"] == "OPPONENT_SUBMITTED":
                message = socket.receive_json()
            assert (message["type"], message["turn"]) == ("TURN_RESOLVED", turn)
            assert_hides_opponent(game_id, seat, message["state"])
    finally:
        connection.__exit__(None, None, None)
