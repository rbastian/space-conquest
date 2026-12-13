from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from src.server.main import app


def test_player_debug_preference_does_not_reveal_unvisited_enemy_home():
    with TestClient(app) as client:
        created = client.post("/api/games", json={"seed": 42}).json()
        game_id = created["game_id"]
        p1 = created["seats"]["p1"]["token"]
        p2 = created["seats"]["p2"]["token"]
        state_url = f"/api/games/{game_id}/state"
        p2_view = client.get(state_url, params={"token": p2}).json()["state"]
        enemy_home = next(star["id"] for star in p2_view["yourStars"] if star["isHome"])

        payloads = {}
        response = client.get(state_url, params={"token": p1, "debug": "true"})
        if response.status_code == 200:
            payloads["HTTP state"] = response.json()
        else:
            assert 400 <= response.status_code < 500

        try:
            url = f"/ws/games/{game_id}?token={p1}&debug=true"
            with client.websocket_connect(url) as socket:
                payloads["WebSocket CONNECTED"] = socket.receive_json()
                for token in (p1, p2):
                    submitted = client.post(
                        f"/api/games/{game_id}/orders", json={"token": token, "orders": []}
                    )
                    assert submitted.status_code == 200
                resolved = socket.receive_json()
                assert resolved["type"] == "TURN_RESOLVED"
                payloads["WebSocket TURN_RESOLVED"] = resolved
        except WebSocketDisconnect:
            pass  # A policy that rejects the debug connection also keeps the view private.

    observed = {
        label: next(star["owner"] for star in payload["state"]["stars"] if star["id"] == enemy_home)
        for label, payload in payloads.items()
    }
    assert observed == dict.fromkeys(observed)
