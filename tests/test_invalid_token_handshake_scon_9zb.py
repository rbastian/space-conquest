"""scon-9zb: a bad or missing token on a real game gets close code 1008, not 403.

Criterion 1: against a real Uvicorn server the upgrade succeeds (no HTTP
rejection) and the server then closes the WebSocket with code 1008, sending no
game data first. TestClient reports 1008 either way, so it cannot show this.
Criterion 2 is these tests. Criterion 3 is the project gate.

Interface assumed by these tests
--------------------------------
Only the existing routes `POST /api/games` and `/ws/games/{game_id}` of
`src.server.main.app`.
"""

import asyncio
import socket
from urllib.parse import urlencode

import pytest
import uvicorn
from fastapi.testclient import TestClient
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from src.server.main import app


def _create_game():
    return TestClient(app).post("/api/games", json={"seed": 42}).json()


def _assert_upgrades_then_closes_1008(path):
    async def run():
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            host, port = listener.getsockname()
            server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
            serving = asyncio.create_task(server.serve(sockets=[listener]))

            try:

                async def wait_for_server():
                    while not server.started:
                        if serving.done():
                            await serving
                            pytest.fail("Uvicorn stopped before startup")
                        await asyncio.sleep(0.01)

                await asyncio.wait_for(wait_for_server(), timeout=5)
                # An HTTP rejection raises InvalidStatus here, before any frame.
                async with connect(f"ws://{host}:{port}{path}", open_timeout=5) as ws:
                    # The first thing received is the close: no game data is sent.
                    with pytest.raises(ConnectionClosed) as closed:
                        await asyncio.wait_for(ws.recv(), timeout=5)
                assert closed.value.rcvd is not None
                assert closed.value.rcvd.code == 1008
            finally:
                server.should_exit = True
                await serving

    asyncio.run(run())


@pytest.mark.parametrize(
    "query",
    ["?token=bad", "", "?token=", "?" + urlencode({"token": "invalid-token-é"})],
    ids=["invalid", "missing", "empty", "accented"],
)
def test_ac1_bad_or_missing_token_on_real_game_upgrades_then_closes_1008(query):
    game_id = _create_game()["game_id"]

    _assert_upgrades_then_closes_1008(f"/ws/games/{game_id}{query}")


def test_ac1_token_from_another_game_upgrades_then_closes_1008():
    game_id = _create_game()["game_id"]
    other_token = _create_game()["seats"]["p1"]["token"]

    query = urlencode({"token": other_token})
    _assert_upgrades_then_closes_1008(f"/ws/games/{game_id}?{query}")
