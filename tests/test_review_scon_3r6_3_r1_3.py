import asyncio
from threading import Event

from fastapi import HTTPException

from src.models.game import Game
from src.models.order import Order
from src.server.main import sessions, submit_orders
from src.server.schemas.requests import SubmitOrdersRequest
from src.server.schemas.responses import SubmitOrdersResponse


class WaitingController:
    def __init__(self):
        self.started = Event()
        self.release = Event()

    def get_orders(self, game: Game) -> list[Order]:
        self.started.set()
        if not self.release.wait(timeout=5):
            raise TimeoutError("The test did not release the controller")
        return []


def test_overlapping_submissions_for_one_turn_reject_the_duplicate():
    async def run():
        session = await sessions.create_session(seed=42)
        controller = WaitingController()
        session.seats["p2"].controller = controller
        request = SubmitOrdersRequest(token=session.seats["p1"].token, orders=[])
        duplicate_started = asyncio.Event()

        async def submit_again():
            duplicate_started.set()
            return await submit_orders(session.id, request)

        try:
            first = asyncio.create_task(submit_orders(session.id, request))
            assert await asyncio.to_thread(controller.started.wait, 5)
            assert session.game.turn == 1

            duplicate = asyncio.create_task(submit_again())
            await duplicate_started.wait()
            controller.release.set()
            accepted, rejected = await asyncio.gather(first, duplicate, return_exceptions=True)

            assert isinstance(accepted, SubmitOrdersResponse), accepted
            assert accepted.turn == 2
            assert isinstance(rejected, HTTPException), rejected
            assert rejected.status_code == 409
            assert session.game.turn == 2
        finally:
            controller.release.set()
            sessions.delete(session.id)

    asyncio.run(run())
