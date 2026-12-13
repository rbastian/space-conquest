"""Acceptance tests for scon-d8f: a transient controller error leaves the match stuck.

Interface assumed by these tests
--------------------------------
Nothing new. They use the existing HTTP API, and make a controller seat by
setting `session.seats[seat].controller`.

- The submission during which the controller raises still answers 500.
- After it, the human's orders are no longer held: `GET .../state` reports
  `submitted: false`, and the same seat may submit again (no 409).
- The retry asks the controller again and resolves the turn with the orders sent
  in the retry, not those of the failed request.

Criterion 3 is the project gate: `uv run ruff check && uv run pytest -q`.
"""

import pytest
from fastapi.testclient import TestClient

from src.server.main import app, sessions

# (human seat, controller seat): a controller may sit in either seat
SEATINGS = [("p1", "p2"), ("p2", "p1")]


@pytest.fixture
def client():
    sessions.sessions.clear()
    with TestClient(app) as test_client:
        yield test_client
    sessions.sessions.clear()


class FlakyController:
    """Times out on its first call, returns no orders thereafter."""

    def __init__(self):
        self.calls = 0

    def get_orders(self, game):
        self.calls += 1
        if self.calls == 1:
            raise TimeoutError("controller timed out")
        return []


class Match:
    """A game with one human seat and one controller seat, driven over HTTP."""

    def __init__(self, client: TestClient, human: str, other: str, controller):
        self.client = client
        response = client.post("/api/games", json={"seed": 42})
        assert response.status_code == 200, response.text
        created = response.json()
        self.id = created["game_id"]
        self.token = created["seats"][human]["token"]
        self.human = human
        session = sessions.get(self.id)
        assert session is not None
        self.session = session
        self.session.seats[other].controller = controller

    def send(self, ships: int) -> list[dict]:
        """An order sending `ships` from the human's home to a neutral star."""
        game = self.session.game
        dest = next(star.id for star in game.stars if star.owner is None)
        return [{"from": game.players[self.human].home_star, "to": dest, "ships": ships}]

    def submit(self, orders: list[dict]):
        return self.client.post(
            f"/api/games/{self.id}/orders", json={"token": self.token, "orders": orders}
        )

    def state(self) -> dict:
        response = self.client.get(f"/api/games/{self.id}/state", params={"token": self.token})
        assert response.status_code == 200, response.text
        return response.json()


@pytest.mark.parametrize(("human", "other"), SEATINGS)
def test_ac1_ac2_retry_after_controller_timeout_resolves_the_turn(client, human, other):
    controller = FlakyController()
    match = Match(client, human, other, controller)

    assert match.submit([]).status_code == 500

    retry = match.submit([])

    assert retry.status_code == 200, retry.text
    assert retry.json()["status"] == "turn_resolved"
    assert retry.json()["turn"] == 2
    assert controller.calls == 2
    state = match.state()
    assert state["turn"] == 2
    assert state["submitted"] is False


@pytest.mark.parametrize(("human", "other"), SEATINGS)
def test_ac1_controller_timeout_does_not_leave_the_humans_orders_locked(client, human, other):
    match = Match(client, human, other, FlakyController())

    assert match.submit(match.send(1)).status_code == 500

    state = match.state()
    assert state["turn"] == 1
    assert state["submitted"] is False
    assert state["phase"] == "AWAITING_ORDERS"


def test_ac1_retry_resolves_with_the_orders_sent_in_the_retry(client):
    failed = Match(client, "p1", "p2", FlakyController())
    working = FlakyController()
    working.calls = 1  # already past its one failure
    clean = Match(client, "p1", "p2", working)

    assert failed.submit(failed.send(1)).status_code == 500
    retry = failed.submit(failed.send(2))
    expected = clean.submit(clean.send(2))

    assert retry.status_code == 200, retry.text
    assert expected.status_code == 200, expected.text
    assert retry.json()["errors"] == []
    assert retry.json()["state"] == expected.json()["state"]
