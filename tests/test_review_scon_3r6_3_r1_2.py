"""scon-165: an invalid token containing an accented character is rejected.

Covers acceptance criteria 1 and 2: state and orders answer 403, and the
WebSocket is closed with code 1008. Criterion 3 is the project gate.

Interface assumed by these tests
--------------------------------
Only the existing HTTP and WebSocket routes of `src.server.main.app`.
"""

from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from src.server.main import app


@pytest.mark.parametrize("transport", ["state", "orders", "websocket"])
def test_invalid_seat_token_with_accent_is_rejected(transport):
    with TestClient(app, raise_server_exceptions=False) as client:
        game_id = client.post("/api/games", json={"seed": 42}).json()["game_id"]
        token = "invalid-token-é"

        if transport == "state":
            response = client.get(f"/api/games/{game_id}/state", params={"token": token})
            assert response.status_code == 403
        elif transport == "orders":
            response = client.post(
                f"/api/games/{game_id}/orders", json={"token": token, "orders": []}
            )
            assert response.status_code == 403
        else:
            query = urlencode({"token": token})
            with pytest.raises(WebSocketDisconnect) as rejected:
                with client.websocket_connect(f"/ws/games/{game_id}?{query}"):
                    pytest.fail("The invalid token opened a WebSocket")
            assert rejected.value.code == 1008
