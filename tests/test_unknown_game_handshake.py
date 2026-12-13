"""scon-ay3: an unknown game is not rejected at the WebSocket handshake.

Criterion 1: the upgrade succeeds (no HTTP rejection) and the server then closes
the WebSocket with code 1008. The test from the bead, which connects without a
token, covers criterion 2 in test_review_scon_3r6_3_r1_4.py. These connect the
way a player's join link does, with a token. Criterion 3 is the project gate.

Interface assumed by these tests
--------------------------------
Only the existing route `/ws/games/{game_id}` of `src.server.main.app`.
"""

import asyncio
import socket

import pytest
import uvicorn
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from src.server.main import app


@pytest.mark.parametrize("query", ["?token=not-a-token", "?token=not-a-token&debug=true"])
def test_ac1_unknown_game_with_token_upgrades_then_closes_1008(query):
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
                url = f"ws://{host}:{port}/ws/games/game-00000000{query}"
                # An HTTP rejection raises InvalidStatus here, before any frame.
                async with connect(url, open_timeout=5) as ws:
                    # The first thing received is the close: no game data is sent.
                    with pytest.raises(ConnectionClosed) as closed:
                        await asyncio.wait_for(ws.recv(), timeout=5)
                assert closed.value.rcvd is not None
                assert closed.value.rcvd.code == 1008
            finally:
                server.should_exit = True
                await serving

    asyncio.run(run())
