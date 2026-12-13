import asyncio
import socket

import pytest
import uvicorn
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosedError

from src.server.main import app


def test_unknown_game_sends_websocket_policy_violation_close_frame():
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
                url = f"ws://{host}:{port}/ws/games/game-00000000"
                with pytest.raises(ConnectionClosedError) as closed:
                    async with connect(url, open_timeout=5) as ws:
                        await asyncio.wait_for(ws.recv(), timeout=5)
                assert closed.value.rcvd is not None
                assert closed.value.rcvd.code == 1008
            finally:
                server.should_exit = True
                await serving

    asyncio.run(run())
