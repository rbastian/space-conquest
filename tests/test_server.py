"""Server tests for scon-3r6.3: two player seats, human-vs-human web play.

Interface assumed by these tests
--------------------------------
Module level
- `src.server.main.app` is the FastAPI app; `src.server.main.sessions` is the
  `GameSessionManager`, with `.sessions` (dict) and `.get(game_id)`.

Session model (`src/server/session.py`)
- `GameSession.seats` is a dict keyed "p1"/"p2"; each seat has `player_id`,
  `token`, `controller`, `pending_orders`, `connections`.
- A controller seat is made by setting `session.seats["p2"].controller` to an
  object with `get_orders(game)`. The tests then submit p1's orders through the
  HTTP API, so no GameSession method name is assumed for submitting.
- `session.get_state_for_human(player_id)` and
  `session.get_last_turn_events(player_id)` (names kept, `player_id` added).
- `session.game` and `session.executor` keep their names.

HTTP
- `POST /api/games` body `{"seed": int}` (seed optional) returns
  `{"game_id": str, "seats": {"p1": {"token", "join_url"}, "p2": {...}}}`.
- `GET /api/games/{id}/state?token=` returns the existing `turn`, `phase`,
  `winner`, `state`, `events`, plus top-level `submitted: bool` (has this seat
  submitted in the current turn).
- `POST /api/games/{id}/orders` body `{"token", "orders": [{"from","to","ships"}]}`.
  - other seat still to submit: `"status": "waiting_for_opponent"`;
  - turn resolved: top-level `turn` and `state` (the submitter's new view);
  - validation errors: `"accepted": false` and a non-empty `errors` list, as today.

WebSocket `/ws/games/{id}?token=`
- on connect: `{"type": "CONNECTED", "turn", "state", "submitted"}`.
- `{"type": "PING"}` is still answered with `{"type": "PONG"}` (the tests use it
  to collect every message queued so far).
- `{"type": "OPPONENT_SUBMITTED"}`, `{"type": "TURN_RESOLVED", "turn", "state",
  "events"}`, `{"type": "GAME_OVER", "winner", ...}`.

Acceptance criteria not tested here
- 4 is a LOOK criterion.
- 6: `uv run pytest` and `ruff check` are the gate. Format and type checks are
  tested below for the code this bead owns only: `main` already has ty
  diagnostics elsewhere (src/agent and others).
"""

import ast
import copy
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from src.engine.turn_executor import TurnExecutor
from src.models.fleet import Fleet
from src.server.main import app, sessions
from src.server.session import GameSession

ROOT = Path(__file__).resolve().parent.parent
SEATS = ("p1", "p2")


# ============================================
# FIXTURES AND HELPERS
# ============================================


@pytest.fixture
def client():
    sessions.sessions.clear()
    with TestClient(app) as test_client:
        yield test_client
    sessions.sessions.clear()


class Match:
    """One created game, driven through the HTTP and WebSocket API."""

    def __init__(self, client: TestClient, seed: int = 42):
        self.client = client
        response = client.post("/api/games", json={"seed": seed})
        assert response.status_code == 200, response.text
        self.created = response.json()
        self.id: str = self.created["game_id"]
        self.tokens: dict[str, str] = {s: self.created["seats"][s]["token"] for s in SEATS}

    @property
    def session(self) -> GameSession:
        session = sessions.get(self.id)
        assert session is not None
        return session

    def state(self, seat: str) -> dict:
        response = self.client.get(
            f"/api/games/{self.id}/state", params={"token": self.tokens[seat]}
        )
        assert response.status_code == 200, response.text
        return response.json()

    def submit(self, seat: str, orders: list[dict] | None = None):
        return self.client.post(
            f"/api/games/{self.id}/orders",
            json={"token": self.tokens[seat], "orders": orders or []},
        )

    def submit_ok(self, seat: str, orders: list[dict] | None = None) -> dict:
        response = self.submit(seat, orders)
        assert response.status_code == 200, response.text
        return response.json()

    def ws(self, seat: str):
        return self.client.websocket_connect(f"/ws/games/{self.id}?token={self.tokens[seat]}")

    def home(self, seat: str) -> str:
        return self.session.game.players[seat].home_star

    def neutral(self) -> str:
        return next(star.id for star in self.session.game.stars if star.owner is None)

    def send_one(self, seat: str, ships: int = 1) -> list[dict]:
        return [{"from": self.home(seat), "to": self.neutral(), "ships": ships}]

    def add_fleet(self, owner: str, dest: str, ships: int) -> None:
        """Put a fleet one turn away from `dest`."""
        self.session.game.fleets.append(
            Fleet(
                id=f"{owner}-900",
                owner=owner,
                ships=ships,
                origin=self.home(owner),
                dest=dest,
                dist_remaining=1,
                rationale="attack",
            )
        )


def drain(ws) -> list[dict]:
    """Every message queued on the socket so far."""
    ws.send_json({"type": "PING"})
    messages = []
    while (message := ws.receive_json())["type"] != "PONG":
        messages.append(message)
    return messages


def only(messages: list[dict], kind: str) -> dict:
    found = [m for m in messages if m["type"] == kind]
    assert len(found) == 1, f"expected one {kind}, got {[m['type'] for m in messages]}"
    return found[0]


def walk(value):
    """Every dict nested anywhere in a JSON value."""
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def assert_fogged(match: Match, seat: str, state: dict) -> None:
    """`state` shows `seat` nothing it has not seen.

    A visited star the seat does not control shows everything but its garrison
    (scon-jsn.1); an unvisited one shows nothing.
    """
    game = match.session.game
    visited = game.players[seat].visited_stars
    real = {star.id: star for star in game.stars}
    homes = {player.home_star for player in game.players.values()}

    assert {s["id"] for s in state["stars"]} == set(real)
    for star in state["stars"]:
        actual = real[star["id"]]
        if actual.owner == seat:
            assert star["owner"] == seat
        elif star["id"] in visited:
            assert star["visited"] is True
            assert star["owner"] == actual.owner
            assert star["baseRU"] == actual.base_ru
            assert star["isHome"] is (star["id"] in homes)
            assert star["ships"] is None, f"{seat} sees the ships at {star['id']}"
        else:
            assert star["visited"] is False
            assert star["owner"] is None, f"{seat} sees the owner of {star['id']}"
            assert star["ships"] == 0, f"{seat} sees the ships at {star['id']}"
            assert star["baseRU"] == 0, f"{seat} sees the RU of {star['id']}"
            assert star["isHome"] is False

    for entry in walk(state):
        if "distRemaining" in entry:
            assert entry["owner"] == seat, f"{seat} sees an enemy fleet"


def fleet_keys(fleets) -> list[tuple]:
    return sorted((f.owner, f.ships, f.origin, f.dest, f.dist_remaining) for f in fleets)


def star_keys(stars) -> list[tuple]:
    return sorted(
        (s.id, s.owner or "", s.npc_ships, sorted(s.stationed_ships.items())) for s in stars
    )


class StubController:
    def __init__(self, orders=None):
        self.orders = orders or []
        self.turns_asked: list[int] = []

    def get_orders(self, game):
        self.turns_asked.append(game.turn)
        return list(self.orders)


# ============================================
# CRITERION 1: no agent / LLM coupling
# ============================================

BANNED_MODULES = re.compile(r"(^|\.)(agent|boto3|botocore|openai|anthropic|ollama|lang\w+)(\.|$)")


def imported_names(path: Path):
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            yield from (f"{module}.{alias.name}" for alias in node.names)


def test_ac1_no_agent_or_llm_imports_in_server_source():
    offenders = [
        f"{path.relative_to(ROOT)}: {name}"
        for path in (ROOT / "src" / "server").rglob("*.py")
        for name in imported_names(path)
        if BANNED_MODULES.search(name)
    ]
    assert offenders == []


def test_ac1_importing_the_server_loads_no_agent_or_llm_module():
    code = (
        "import sys, src.server.main\n"
        "bad = [m for m in sys.modules if m.startswith(('src.agent', 'langchain', "
        "'langgraph', 'boto3', 'openai', 'anthropic', 'ollama'))]\n"
        "print(sorted(bad))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]"


def test_ac1_no_ai_fields_in_request_or_response_schemas():
    from pydantic import BaseModel

    from src.server.schemas import requests, responses

    banned = {"aiProvider", "aiModel", "ai_provider", "ai_model", "aiPlayer", "reasoningEffort"}
    for module in (requests, responses):
        for value in vars(module).values():
            if isinstance(value, type) and issubclass(value, BaseModel):
                assert not banned & set(value.model_fields), value.__name__


def test_ac1_frontend_has_no_ai_fields_or_ai_thinking_phase():
    # scon-jsn.7 requires the label "(requires ANTHROPIC_API_KEY)" in the opponent list.
    banned = re.compile(
        r"aiProvider|aiModel|ai_provider|ai_model|AI_THINKING|bedrock|anthropic(?!_API_KEY)|openai|ollama",
        re.IGNORECASE,
    )
    for name in ("game.js", "index.html"):
        found = banned.findall((ROOT / "frontend" / name).read_text())
        assert found == [], f"frontend/{name}: {sorted(set(found))}"


def test_ac1_frontend_waits_for_opponent_and_joins_by_token():
    script = (ROOT / "frontend" / "game.js").read_text()
    assert "WAITING_FOR_OPPONENT" in script
    assert "TURN_RESOLVED" in script
    assert re.search(r"""\.get\(\s*['"]token['"]\s*\)""", script), "token is not read from URL"
    assert re.search(r"""\.get\(\s*['"]game['"]\s*\)""", script), "game is not read from URL"
    assert "join_url" in script, "the p2 join link is not shown to the creator"


# ============================================
# CRITERION 2: create, join, submit, errors, fog, controller, reconnect
# ============================================


def test_ac2_create_game_returns_two_distinct_seat_tokens(client):
    match = Match(client)

    assert set(match.created["seats"]) == {"p1", "p2"}
    assert match.tokens["p1"] != match.tokens["p2"]
    for token in match.tokens.values():
        # secrets.token_urlsafe(16) is 22 URL-safe characters
        assert re.fullmatch(r"[A-Za-z0-9_-]{22,}", token)
    assert match.session.seats["p1"].token == match.tokens["p1"]
    assert match.session.seats["p2"].token == match.tokens["p2"]
    assert all(match.session.seats[s].controller is None for s in SEATS)
    assert match.session.game.turn == 1


def test_ac2_create_game_needs_no_seed(client):
    response = client.post("/api/games", json={})
    assert response.status_code == 200, response.text
    assert set(response.json()["seats"]) == {"p1", "p2"}


def test_ac2_join_url_carries_game_and_token_and_serves_the_frontend(client):
    match = Match(client)
    for seat in SEATS:
        url = match.created["seats"][seat]["join_url"]
        query = parse_qs(urlparse(url).query)
        assert query["game"] == [match.id]
        assert query["token"] == [match.tokens[seat]]
        page = client.get(url)
        assert page.status_code == 200
        assert "text/html" in page.headers["content-type"]


@pytest.mark.parametrize("first,second", [("p1", "p2"), ("p2", "p1")])
def test_ac2_first_submit_waits_and_second_advances_the_turn_for_both(client, first, second):
    match = Match(client)

    waiting = match.submit_ok(first)
    assert waiting["status"] == "waiting_for_opponent"
    assert match.state(first)["turn"] == 1
    assert match.state(first)["submitted"] is True
    assert match.state(second)["submitted"] is False

    resolved = match.submit_ok(second)
    assert resolved.get("status") != "waiting_for_opponent"
    assert resolved["turn"] == 2
    assert resolved["state"] == match.state(second)["state"]
    for seat in SEATS:
        assert match.state(seat)["turn"] == 2
        assert match.state(seat)["submitted"] is False
        assert match.session.seats[seat].pending_orders is None


def test_ac2_two_turns_can_be_played(client):
    match = Match(client)
    for expected_turn in (2, 3):
        match.submit_ok("p1", match.send_one("p1"))
        assert match.submit_ok("p2", match.send_one("p2"))["turn"] == expected_turn


def test_ac2_turn_resolution_matches_todays_execute_turn(client):
    """Orders, then movement/combat/rebellions/victory, then production."""
    match = Match(client)
    orders = {seat: match.send_one(seat, ships=4) for seat in SEATS}
    expected = copy.deepcopy(match.session.game)

    match.submit_ok("p1", orders["p1"])
    assert fleet_keys(match.session.game.fleets) == fleet_keys(expected.fleets), (
        "orders must not run before both seats have submitted"
    )
    match.submit_ok("p2", orders["p2"])

    from src.models.order import Order

    executor = TurnExecutor()
    expected = executor.execute_phase_orders(
        expected,
        {
            seat: [Order(from_star=o["from"], to_star=o["to"], ships=o["ships"]) for o in batch]
            for seat, batch in orders.items()
        },
    )
    expected, _, _, _ = executor.execute_pre_turn_logic(expected)
    expected = executor.execute_phase_production(expected)

    actual = match.session.game
    assert actual.turn == expected.turn
    assert fleet_keys(actual.fleets) == fleet_keys(expected.fleets)
    assert star_keys(actual.stars) == star_keys(expected.stars)


def test_ac2_second_submit_in_one_turn_is_409_and_does_not_revise(client):
    match = Match(client)
    match.submit_ok("p1", match.send_one("p1", ships=1))

    assert match.submit("p1", match.send_one("p1", ships=3)).status_code == 409
    assert match.state("p1")["turn"] == 1

    match.submit_ok("p2")
    sent = [f["ships"] for f in match.state("p1")["state"]["yourFleets"]]
    assert sent == [1]
    # the lock lasts for one turn only
    assert match.submit_ok("p1")["status"] == "waiting_for_opponent"


@pytest.mark.parametrize("ships", [999, 0], ids=["over-commitment", "malformed"])
def test_ac2_invalid_orders_return_errors_and_still_count(client, ships):
    match = Match(client)

    body = match.submit_ok("p1", match.send_one("p1", ships=ships))
    assert body["accepted"] is False
    assert body["errors"]
    assert match.state("p1")["submitted"] is True
    assert match.submit("p1").status_code == 409

    assert match.submit_ok("p2")["turn"] == 2
    assert match.state("p1")["state"]["yourFleets"] == []


def test_ac2_invalid_orders_from_the_last_seat_are_returned_and_turn_advances(client):
    match = Match(client)
    match.submit_ok("p1")

    body = match.submit_ok("p2", match.send_one("p2", ships=999))
    assert body["errors"]
    assert match.state("p1")["turn"] == 2
    assert match.state("p2")["turn"] == 2


def bad_tokens(match: Match) -> dict:
    other = Match(match.client, seed=7)
    return {"unknown": "not-a-token", "empty": "", "another game's": other.tokens["p1"]}


def test_ac2_bad_or_missing_token_is_403_on_state(client):
    match = Match(client)
    url = f"/api/games/{match.id}/state"

    assert client.get(url).status_code == 403
    for label, token in bad_tokens(match).items():
        assert client.get(url, params={"token": token}).status_code == 403, label


def test_ac2_bad_or_missing_token_is_403_on_orders(client):
    match = Match(client)
    url = f"/api/games/{match.id}/orders"

    assert client.post(url, json={"orders": []}).status_code == 403
    for label, token in bad_tokens(match).items():
        response = client.post(url, json={"token": token, "orders": []})
        assert response.status_code == 403, label
    assert all(match.state(s)["submitted"] is False for s in SEATS)


@pytest.mark.parametrize("query", ["", "?token=not-a-token"], ids=["missing", "unknown"])
def test_ac2_websocket_refuses_bad_or_missing_token(client, query):
    match = Match(client)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/games/{match.id}{query}") as ws:
            ws.receive_json()
    assert all(not match.session.seats[s].connections for s in SEATS)


def test_ac2_unknown_game_is_404(client):
    assert client.get("/api/games/nope/state", params={"token": "x"}).status_code == 404
    response = client.post("/api/games/nope/orders", json={"token": "x", "orders": []})
    assert response.status_code == 404


def test_ac2_unknown_game_websocket_closes_1008(client):
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect("/ws/games/nope?token=x") as ws:
            ws.receive_json()
    assert closed.value.code == 1008


@pytest.mark.parametrize("seat", SEATS)
def test_ac2_each_seats_state_hides_unvisited_stars(client, seat):
    match = Match(client)
    state = match.state(seat)["state"]

    assert_fogged(match, seat, state)
    assert [s["id"] for s in state["yourStars"]] == [match.home(seat)]
    enemy_home = match.home("p2" if seat == "p1" else "p1")
    enemy = next(s for s in state["stars"] if s["id"] == enemy_home)
    assert (enemy["owner"], enemy["ships"], enemy["baseRU"]) == (None, 0, 0)
    assert enemy["isHome"] is False
    assert enemy["visited"] is False


def test_ac2_state_stays_fogged_after_turns_with_fleets_in_flight(client):
    match = Match(client)
    for _ in range(2):
        match.submit_ok("p1", match.send_one("p1"))
        resolved = match.submit_ok("p2", match.send_one("p2"))
        assert_fogged(match, "p2", resolved["state"])
        for seat in SEATS:
            assert_fogged(match, seat, match.state(seat)["state"])


def test_ac2_events_and_state_are_filtered_by_player_id(client):
    match = Match(client)
    game = match.session.game
    game.hyperspace_losses_last_turn = [{"owner": s, "ships": 1} for s in SEATS]
    game.combats_last_turn = [
        {"star_id": match.home(s), "attacker": s, "defender": "npc"} for s in SEATS
    ]
    game.rebellions_last_turn = [{"star": match.home(s), "owner": s} for s in SEATS]

    for seat in SEATS:
        events = match.session.get_last_turn_events(seat)
        assert [e["owner"] for e in events["hyperspaceLosses"]] == [seat]
        assert [e["star_id"] for e in events["combat"]] == [match.home(seat)]
        assert [e["star"] for e in events["rebellions"]] == [match.home(seat)]
        assert match.state(seat)["events"] == events
        assert_fogged(match, seat, match.session.get_state_for_human(seat))


def test_ac2_stub_controller_fills_p2(client):
    match = Match(client)
    home = next(s for s in match.session.game.stars if s.id == match.home("p2"))
    # far enough that the fleet is still in flight after the turn resolves
    far = max(
        (s for s in match.session.game.stars if s.owner is None),
        key=lambda s: max(abs(s.x - home.x), abs(s.y - home.y)),
    )
    target = far.id
    from src.models.order import Order

    stub = StubController([Order(from_star=match.home("p2"), to_star=target, ships=2)])
    match.session.seats["p2"].controller = stub

    assert stub.turns_asked == []
    first = match.submit_ok("p1")
    assert first.get("status") != "waiting_for_opponent"
    assert first["turn"] == 2
    assert stub.turns_asked == [1]
    assert [(f.owner, f.dest, f.ships) for f in match.session.game.fleets] == [("p2", target, 2)]
    assert_fogged(match, "p1", first["state"])

    assert match.submit_ok("p1")["turn"] == 3
    assert stub.turns_asked == [1, 2]


def test_ac2_reconnect_returns_current_state_and_submission_status(client):
    match = Match(client)
    with match.ws("p1") as ws:
        hello = ws.receive_json()
    assert hello["type"] == "CONNECTED"
    assert (hello["turn"], hello["submitted"]) == (1, False)

    match.submit_ok("p1")
    with match.ws("p1") as ws:
        again = ws.receive_json()
    assert (again["type"], again["turn"], again["submitted"]) == ("CONNECTED", 1, True)
    assert again["state"] == match.state("p1")["state"]
    with match.ws("p2") as ws:
        assert ws.receive_json()["submitted"] is False


def test_ac2_reconnect_after_the_turn_resolved_while_away(client):
    match = Match(client)
    with match.ws("p1") as ws:
        ws.receive_json()
    match.submit_ok("p1")
    assert match.submit_ok("p2")["turn"] == 2

    with match.ws("p1") as ws:
        hello = ws.receive_json()
    assert (hello["turn"], hello["submitted"]) == (2, False)
    assert hello["state"] == match.state("p1")["state"]


# ============================================
# CRITERION 3: WebSocket sends are per seat
# ============================================


def test_ac3_connect_sends_each_seat_only_its_own_view(client):
    match = Match(client)
    with match.ws("p1") as p1, match.ws("p2") as p2:
        for seat, ws in (("p1", p1), ("p2", p2)):
            hello = ws.receive_json()
            assert hello["state"] == match.state(seat)["state"]
            assert_fogged(match, seat, hello["state"])
        assert len(match.session.seats["p1"].connections) == 1
        assert len(match.session.seats["p2"].connections) == 1


def test_ac3_opponent_submitted_goes_only_to_the_other_seat_without_orders(client):
    match = Match(client)
    with match.ws("p1") as p1, match.ws("p2") as p2:
        p1.receive_json()
        p2.receive_json()

        match.submit_ok("p1", match.send_one("p1", ships=3))

        assert drain(p1) == []
        messages = drain(p2)
        assert [m["type"] for m in messages] == ["OPPONENT_SUBMITTED"]
        for entry in walk(messages):
            assert not {"orders", "from", "to", "ships"} & set(entry)


def test_ac3_turn_resolved_gives_each_socket_its_own_state_and_events(client):
    match = Match(client)
    target = match.neutral()
    match.add_fleet("p1", target, ships=50)
    with match.ws("p1") as p1, match.ws("p2") as p2:
        p1.receive_json()
        p2.receive_json()

        match.submit_ok("p1", match.send_one("p1"))
        drain(p2)
        match.submit_ok("p2", match.send_one("p2"))

        sockets = {"p1": p1, "p2": p2}
        resolved = {seat: only(drain(ws), "TURN_RESOLVED") for seat, ws in sockets.items()}

    for seat, message in resolved.items():
        assert message["turn"] == 2
        assert message["state"] == match.state(seat)["state"]
        assert message["events"] == match.state(seat)["events"]
        assert_fogged(match, seat, message["state"])
    assert target in [c["star_id"] for c in resolved["p1"]["events"]["combat"]]
    assert target not in [c["star_id"] for c in resolved["p2"]["events"]["combat"]]


def test_ac3_one_seats_debug_query_does_not_unfog_the_other_seat(client):
    match = Match(client)
    url = f"/ws/games/{match.id}?token={match.tokens['p1']}&debug=true"
    with match.ws("p2") as p2, client.websocket_connect(url) as p1:
        p2.receive_json()
        p1.receive_json()

        match.submit_ok("p1")
        match.submit_ok("p2")

        message = only(drain(p2), "TURN_RESOLVED")
    assert_fogged(match, "p2", message["state"])


def test_ac3_all_sockets_of_one_seat_are_told_and_closed_ones_are_dropped(client):
    match = Match(client)
    with match.ws("p2") as gone:
        gone.receive_json()
    with match.ws("p2") as a, match.ws("p2") as b:
        a.receive_json()
        b.receive_json()
        match.submit_ok("p1")
        only(drain(a), "OPPONENT_SUBMITTED")
        only(drain(b), "OPPONENT_SUBMITTED")
        assert len(match.session.seats["p2"].connections) == 2
    assert match.submit_ok("p2")["turn"] == 2


def test_ac3_game_over_is_sent_to_both_seats(client):
    match = Match(client)
    match.add_fleet("p1", match.home("p2"), ships=100)
    with match.ws("p1") as p1, match.ws("p2") as p2:
        p1.receive_json()
        p2.receive_json()

        match.submit_ok("p1")
        match.submit_ok("p2")

        for ws in (p1, p2):
            assert only(drain(ws), "GAME_OVER")["winner"] == "p1"


# ============================================
# CRITERION 5: two-player, in-memory games
# ============================================


def test_ac5_games_are_independent_and_have_exactly_two_seats(client):
    first, second = Match(client, seed=1), Match(client, seed=2)
    assert set(first.session.seats) == set(second.session.seats) == {"p1", "p2"}
    assert len({*first.tokens.values(), *second.tokens.values()}) == 4

    first.submit_ok("p1")
    first.submit_ok("p2")
    assert first.state("p1")["turn"] == 2
    assert second.state("p1")["turn"] == 1
    assert second.state("p1")["submitted"] is False


# ============================================
# CRITERION 6: format and type checks for this bead's code
# ============================================


@pytest.mark.parametrize(
    "command",
    [
        ["ruff", "format", "--check", "src/server", "tests/test_server.py", "run_server.py"],
        ["ty", "check", "src/server", "run_server.py"],
    ],
    ids=["ruff-format", "ty"],
)
def test_ac6_server_code_passes(command):
    result = subprocess.run(
        [sys.executable, "-m", *command],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
