"""Tests for scon-tnt: overlapping submissions must not advance the game twice.

Interface assumed by these tests
--------------------------------
Nothing new. `src.server.main.submit_orders(game_id, request)` keeps its
signature and request body (no turn number is added to the request), and a
duplicate is refused with `HTTPException(status_code=409)`.

The review's own test (criterion 2) is in `test_review_scon_3r6_3_r1_3.py`.
Criterion 3 is the project gate.
"""

import asyncio
from threading import Event
from typing import cast

from fastapi import HTTPException, WebSocket

from src.models.game import Game
from src.models.order import Order
from src.server.main import sessions, submit_orders
from src.server.schemas.requests import SubmitOrdersRequest


class CountingController:
    """Controller that pauses until released and records the turns it was asked for."""

    def __init__(self):
        self.started = Event()
        self.release = Event()
        self.turns: list[int] = []

    def get_orders(self, game: Game) -> list[Order]:
        self.turns.append(game.turn)
        self.started.set()
        if not self.release.wait(timeout=5):
            raise TimeoutError("The test did not release the controller")
        return []


class PausingSocket:
    """Stand-in WebSocket whose send blocks, keeping the sender inside its request."""

    def __init__(self):
        self.sending = asyncio.Event()
        self.release = asyncio.Event()

    async def send_json(self, message: dict) -> None:
        self.sending.set()
        await asyncio.wait_for(self.release.wait(), timeout=5)


def test_criterion_1_rejected_duplicate_does_not_consume_the_next_turn():
    async def run():
        session = await sessions.create_session(seed=42)
        controller = CountingController()
        session.seats["p2"].controller = controller
        request = SubmitOrdersRequest(token=session.seats["p1"].token, orders=[])

        try:
            first = asyncio.create_task(submit_orders(session.id, request))
            assert await asyncio.to_thread(controller.started.wait, 5)
            duplicate = asyncio.create_task(submit_orders(session.id, request))
            await asyncio.sleep(0)  # let the duplicate reach the session while turn 1 is open
            controller.release.set()
            _, rejected = await asyncio.gather(first, duplicate, return_exceptions=True)

            assert isinstance(rejected, HTTPException), rejected
            assert rejected.status_code == 409
            assert controller.turns == [1]
            assert session.seats["p1"].pending_orders is None

            # A submission made after turn 1 resolved belongs to turn 2 and is accepted.
            following = await submit_orders(session.id, request)
            assert following.accepted
            assert following.status == "turn_resolved"
            assert following.turn == 3
            assert controller.turns == [1, 2]
        finally:
            controller.release.set()
            sessions.delete(session.id)

    asyncio.run(run())


def test_criterion_1_overlapping_submission_from_the_other_seat_is_still_accepted():
    """Guard: only a repeat from the same seat is a duplicate (passes before the fix)."""

    async def run():
        session = await sessions.create_session(seed=42)
        socket = PausingSocket()
        # Broadcasting only calls send_json, which the test double implements.
        session.seats["p2"].connections.add(cast(WebSocket, socket))

        def request_for(seat_id: str) -> SubmitOrdersRequest:
            return SubmitOrdersRequest(token=session.seats[seat_id].token, orders=[])

        try:
            first = asyncio.create_task(submit_orders(session.id, request_for("p1")))
            await asyncio.wait_for(socket.sending.wait(), timeout=5)
            second = asyncio.create_task(submit_orders(session.id, request_for("p2")))
            await asyncio.sleep(0)  # let p2 reach the session while p1's request is open
            socket.release.set()
            waiting, resolved = await asyncio.gather(first, second)

            assert waiting.status == "waiting_for_opponent"
            assert resolved.accepted
            assert resolved.status == "turn_resolved"
            assert resolved.turn == 2
            assert session.game.turn == 2
        finally:
            socket.release.set()
            sessions.delete(session.id)

    asyncio.run(run())
