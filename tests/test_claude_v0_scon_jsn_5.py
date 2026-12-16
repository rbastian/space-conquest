"""scon-jsn.5: the claude:v0 minimalist LLM opponent.

Interface assumed by these tests
--------------------------------
`src/players/claude_common.py`:

- `resolve_model(model: str) -> str`: `haiku`, `sonnet`, `opus` become the IDs in
  the spec; any other non-empty string is returned unchanged.

`src/players/claude_v0.py`:

- `ClaudeV0Player(model="sonnet", client=None, max_scratchpad_chars=2000)` with
  `get_orders(obs)`, `usage_stats()`, the public attribute `scratchpad: str`
  ("" at the start) and `reset(player_id: str | None = None, seed: int | None = None)`,
  so both the spec's `reset()` and the controller hook `reset(player_id, seed)` work.
- One turn is one call to `client.messages.create(...)` with keyword arguments only
  (no streaming, no beta endpoint): `model`, `max_tokens`, `system` (a list of text
  blocks), `messages` (one `user` message; earlier turns are not replayed, the
  scratchpad is the only memory), `tools`, `tool_choice`. The message content is a
  string or a list of text blocks. Apart from the observation JSON it holds only the
  scratchpad and short labels (under 500 characters on the first turn).
- The system prompt's text contains "Chebyshev", "18", "rebel", "hyperspace",
  "0.02" and "0.99" (any letter case).
- The response is an `anthropic.types.Message`.
- With no injected client the player builds one as `anthropic.Anthropic()`, looked
  up on the `anthropic` module when it is built (`import anthropic`, not
  `from anthropic import Anthropic`).

An order that over-commits a star may be dropped or clamped to the ships left: the
spec says "filters/clamps", so both are accepted.

No test calls the live API. Criterion 7 (ruff, ty, pytest) is the gate itself; the
`ty check` part already runs inside pytest (tests/test_ty_check_scon_d8i.py).
"""

import ast
import json
import logging
import re
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import anthropic
import pytest
from anthropic.types import Message, TextBlock, ToolUseBlock, Usage

from src.env import Controller, GameEnv
from src.env.observation import (
    ObservedStar,
    PlayerObservation,
    observation_to_dict,
)
from src.models.order import Order
from src.players.claude_common import resolve_model
from src.players.claude_v0 import ClaudeV0Player
from src.players.registry import create_controller

try:
    import tomllib  # ty: ignore[import-not-found]
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib  # ty: ignore[import-not-found]

ROOT = Path(__file__).resolve().parents[1]

HAIKU = "claude-haiku-4-5"
SONNET = "claude-sonnet-5-5"
OPUS = "claude-opus-5-5"
CUSTOM = "claude-sonnet-4-5-20250929"

STAT_KEYS = (
    "calls",
    "errors",
    "input_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
    "output_tokens",
)


@pytest.fixture(autouse=True)
def no_real_credentials(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)


# --- Fake Anthropic client ----------------------------------------------------


def usage(input_tokens=0, output_tokens=0, cache_creation=0, cache_read=0) -> Usage:
    return Usage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_creation_input_tokens=cache_creation,
        cache_read_input_tokens=cache_read,
    )


def message(content: list[Any], tokens: Usage | None = None) -> Message:
    return Message(
        id="msg_test",
        type="message",
        role="assistant",
        model=SONNET,
        content=content,
        stop_reason="tool_use",
        usage=tokens or usage(),
    )


def turn(orders: Any = (), scratchpad: str = "", tokens: Usage | None = None) -> Message:
    payload = {
        "orders": list(orders) if isinstance(orders, tuple) else orders,
        "scratchpad": scratchpad,
    }
    return tool_reply(payload, tokens)


def tool_reply(payload: dict[str, Any], tokens: Usage | None = None) -> Message:
    block = ToolUseBlock(type="tool_use", id="toolu_test", name="submit_turn", input=payload)
    return message([block], tokens)


def text_reply(tokens: Usage | None = None) -> Message:
    return message([TextBlock(type="text", text="I would rather just talk.")], tokens)


def move(from_star: str, to_star: str, ships: Any) -> dict[str, Any]:
    return {"from_star": from_star, "to_star": to_star, "ships": ships}


class FakeClient:
    """Stands in for anthropic.Anthropic(): replays replies and records requests."""

    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []
        self.messages = self

    def create(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        reply = self.replies.pop(0) if self.replies else turn()
        if isinstance(reply, BaseException):
            raise reply
        return reply


# --- Observations and request helpers -----------------------------------------


def mine(star_id, x, y, ships, base_ru=2, is_home=False) -> ObservedStar:
    return ObservedStar(star_id, star_id, x, y, True, "me", base_ru, ships, is_home)


def observation(turn_number: int = 3) -> PlayerObservation:
    """A holds 10 ships, B holds 5; C is the opponent's, D is unvisited."""
    stars = (
        mine("A", 0, 0, 10, 4, is_home=True),
        mine("B", 1, 1, 5),
        ObservedStar("C", "C", 5, 5, True, "opponent", 3, None, False),
        ObservedStar("D", "D", 9, 8, False, None, None, None, False),
    )
    return PlayerObservation(
        turn=turn_number,
        player_id="p1",
        home_star="A",
        winner=None,
        stars=stars,
        fleets=(),
        combats_last_turn=[],
        rebellions_last_turn=[],
        hyperspace_losses_last_turn=[],
        order_errors=[],
    )


def sent(orders: list[Order]) -> list[tuple[str, str, int]]:
    return [(o.from_star, o.to_star, o.ships) for o in orders]


def text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    assert all(block["type"] == "text" for block in content), content
    return "\n".join(block["text"] for block in content)


def user_text(request: dict[str, Any]) -> str:
    messages = request["messages"]
    assert len(messages) == 1, messages
    assert messages[0]["role"] == "user"
    return text_of(messages[0]["content"])


def find_json(text: str, expected: dict[str, Any]) -> tuple[int, str]:
    """Return (start, raw substring) of the JSON object in `text` equal to `expected`."""
    decoder = json.JSONDecoder()
    for start, char in enumerate(text):
        if char != "{":
            continue
        try:
            value, end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            continue
        if value == expected:
            return start, text[start:end]
    raise AssertionError(f"observation JSON not found in user message: {text!r}")


def api_errors() -> list[anthropic.APIError]:
    return [
        anthropic.APIError("boom", request=MagicMock(), body=None),
        anthropic.APIConnectionError(request=MagicMock()),
        anthropic.RateLimitError("slow down", response=MagicMock(status_code=429), body=None),
    ]


# --- Criterion 1: dependency, aliases, registry -------------------------------


def _toml(name: str) -> dict[str, Any]:
    return tomllib.loads((ROOT / name).read_text(encoding="utf-8"))


def test_criterion_1_pyproject_declares_anthropic_as_a_runtime_dependency():
    requirements = _toml("pyproject.toml")["project"]["dependencies"]

    assert any(re.match(r"anthropic(?![\w-])", r) for r in requirements)


def test_criterion_1_uv_lock_includes_anthropic():
    packages = {p["name"]: p for p in _toml("uv.lock")["package"]}

    assert "anthropic" in packages
    assert "anthropic" in {d["name"] for d in packages["space-conquest"]["dependencies"]}


@pytest.mark.parametrize(
    ("alias", "model_id"),
    [
        ("haiku", HAIKU),
        ("sonnet", SONNET),
        ("opus", OPUS),
        (CUSTOM, CUSTOM),
        ("my-model", "my-model"),
    ],
)
def test_criterion_1_model_alias_resolution(alias, model_id):
    assert resolve_model(alias) == model_id


@pytest.mark.parametrize(
    ("spec", "model_id"),
    [
        ("claude:v0", SONNET),
        ("claude:v0:haiku", HAIKU),
        ("claude:v0:sonnet", SONNET),
        ("claude:v0:opus", OPUS),
        (f"claude:v0:{CUSTOM}", CUSTOM),
    ],
)
def test_criterion_1_create_controller_builds_claude_v0(spec, model_id, monkeypatch):
    client = FakeClient()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(anthropic, "Anthropic", lambda *args, **kwargs: client)

    controller = create_controller(spec, seed=7)
    assert isinstance(controller, ClaudeV0Player)
    assert isinstance(controller, Controller)
    controller.get_orders(observation())

    assert [r["model"] for r in client.requests] == [model_id]


@pytest.mark.parametrize(
    ("kwargs", "model_id"),
    [({}, SONNET), ({"model": "haiku"}, HAIKU), ({"model": CUSTOM}, CUSTOM)],
)
def test_criterion_1_constructor_model_is_resolved_in_the_request(kwargs, model_id):
    client = FakeClient()

    ClaudeV0Player(client=client, **kwargs).get_orders(observation())

    assert client.requests[0]["model"] == model_id


def test_criterion_1_unknown_spec_error_lists_claude_v0():
    with pytest.raises(ValueError, match="claude:v0"):
        create_controller("claude:v9")


# --- Criterion 2: prompt, observation, scratchpad -----------------------------


def test_criterion_2_system_prompt_is_cached_ephemeral_and_states_the_rules():
    client = FakeClient()
    player = ClaudeV0Player(client=client)

    player.get_orders(observation(3))
    player.get_orders(observation(4))

    system = client.requests[0]["system"]
    assert {"type": "ephemeral"} in [block.get("cache_control") for block in system]
    rules = text_of(system).lower()
    for fact in ("chebyshev", "18", "rebel", "hyperspace", "0.02", "0.99"):
        assert fact in rules, fact
    # The cached prefix must not change between turns, or the cache never hits.
    assert client.requests[1]["system"] == system


def test_criterion_2_request_offers_the_submit_turn_tool_without_forcing_it():
    client = FakeClient()

    ClaudeV0Player(client=client).get_orders(observation())

    request = client.requests[0]
    assert request["max_tokens"] > 0
    # scon-vbb.14: Claude 5.5 rejects a forced tool choice.
    assert request.get("tool_choice", {"type": "auto"})["type"] == "auto"
    (tool,) = request["tools"]
    assert tool["name"] == "submit_turn"
    properties = tool["input_schema"]["properties"]
    assert properties["orders"]["type"] == "array"
    assert properties["scratchpad"]["type"] == "string"
    order = properties["orders"]["items"]["properties"]
    assert order["from_star"]["type"] == "string"
    assert order["to_star"]["type"] == "string"
    assert order["ships"]["type"] == "integer"


def test_criterion_2_user_message_carries_the_compact_observation_json():
    env = GameEnv()
    observations, _ = env.reset(seed=1)
    obs = observations["p1"]
    client = FakeClient()

    ClaudeV0Player(client=client).get_orders(obs)

    expected = observation_to_dict(obs)
    _, raw = find_json(user_text(client.requests[0]), expected)
    assert "\n" not in raw
    assert len(raw) == len(json.dumps(expected, separators=(",", ":")))


def test_criterion_2_request_has_no_fog_of_war_leaks():
    env = GameEnv()
    observations, _ = env.reset(seed=1)
    client = FakeClient()

    ClaudeV0Player(client=client).get_orders(observations["p1"])

    request = client.requests[0]
    _, raw = find_json(user_text(request), observation_to_dict(observations["p1"]))
    # Nothing but the fog-filtered observation: no second dump of game state.
    rest = user_text(request).replace(raw, "")
    assert len(rest) < 500, rest
    everything = json.dumps(request)
    for internal in ("npc_ships", "stationed_ships", "visited_stars", "rng_seed"):
        assert internal not in everything, internal


def test_criterion_2_player_never_imports_the_game_or_engine():
    tree = ast.parse((ROOT / "src" / "players" / "claude_v0.py").read_text(encoding="utf-8"))
    imported = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported += [f"{node.module or ''}.{alias.name}" for alias in node.names]

    forbidden = {"Game", "GameEnv", "game_env", "engine"}
    assert [name for name in imported if forbidden & set(name.split("."))] == []


def test_criterion_2_scratchpad_is_carried_into_the_next_turn():
    client = FakeClient(
        turn(scratchpad="NOTE-ONE: enemy home is C"),
        turn(scratchpad="NOTE-TWO: stage at B"),
    )
    player = ClaudeV0Player(client=client)
    assert player.scratchpad == ""

    for number in (3, 4, 5):
        player.get_orders(observation(number))

    first, second, third = (user_text(r) for r in client.requests)
    assert "NOTE-" not in first
    assert "NOTE-ONE: enemy home is C" in second
    start, _ = find_json(second, observation_to_dict(observation(4)))
    assert second.index("NOTE-ONE") < start
    assert "NOTE-TWO: stage at B" in third
    assert "NOTE-ONE" not in third


@pytest.mark.parametrize(("kwargs", "limit"), [({}, 2000), ({"max_scratchpad_chars": 10}, 10)])
def test_criterion_2_scratchpad_is_truncated(kwargs, limit):
    note = "q" * (limit - 1) + "Z" + "OVERFLOW"
    client = FakeClient(turn(scratchpad=note))
    player = ClaudeV0Player(client=client, **kwargs)

    player.get_orders(observation(3))
    assert player.scratchpad == note[:limit]
    player.get_orders(observation(4))

    text = user_text(client.requests[1])
    assert note[:limit] in text
    assert "OVERFLOW" not in text
    assert note[: limit + 1] not in text


@pytest.mark.parametrize("reset_args", [(), ("p1", 5)], ids=["reset()", "reset(player_id, seed)"])
def test_criterion_2_reset_clears_the_scratchpad(reset_args):
    client = FakeClient(turn(scratchpad="NOTE-OLD-MATCH"))
    player = ClaudeV0Player(client=client)
    player.get_orders(observation(3))

    player.reset(*reset_args)

    assert player.scratchpad == ""
    player.get_orders(observation(1))
    assert "NOTE-OLD-MATCH" not in user_text(client.requests[1])


# --- Criterion 3: local order sanitising --------------------------------------


def play(*orders: Any) -> list[Order]:
    player = ClaudeV0Player(client=FakeClient(turn(list(orders))))
    return player.get_orders(observation())


def test_criterion_3_legal_orders_pass_through_unchanged():
    result = play(move("A", "C", 6), move("A", "D", 4), move("B", "A", 5))

    assert all(isinstance(order, Order) for order in result)
    assert sent(result) == [("A", "C", 6), ("A", "D", 4), ("B", "A", 5)]


@pytest.mark.parametrize(
    "bad",
    [
        move("C", "A", 1),  # opponent's star
        move("D", "A", 1),  # unvisited star
        move("Z", "A", 1),  # unknown origin
        move("A", "Z", 1),  # unknown destination
        move("A", "A", 1),  # from == to
        move("A", "C", 0),
        move("A", "C", -3),
        move("A", "C", "five"),
        {"from_star": "A", "to_star": "C"},
        "attack C",
    ],
    ids=repr,
)
def test_criterion_3_invalid_order_is_dropped_and_the_rest_survive(bad):
    result = play(bad, move("B", "C", 5))

    assert sent(result) == [("B", "C", 5)]


def test_criterion_3_single_order_over_the_garrison_is_dropped_or_clamped():
    result = play(move("A", "C", 100), move("B", "C", 5))

    assert sent(result) in ([("B", "C", 5)], [("A", "C", 10), ("B", "C", 5)])


def test_criterion_3_cumulative_over_commitment_is_dropped_or_clamped():
    result = play(move("A", "C", 6), move("A", "D", 6), move("A", "B", 3))

    assert sent(result) in (
        [("A", "C", 6), ("A", "B", 3)],  # the second order dropped
        [("A", "C", 6), ("A", "D", 4)],  # the second order clamped
    )


def test_criterion_3_game_env_accepts_the_sanitised_orders_without_errors():
    env = GameEnv()
    observations, _ = env.reset(seed=1)
    obs = observations["p1"]
    home = next(s for s in obs.stars if s.id == obs.home_star)
    assert home.ships is not None
    first, second = [s.id for s in obs.stars if s.id != home.id][:2]
    client = FakeClient(
        turn(
            [
                move(home.id, first, home.ships - 1),
                move(home.id, second, home.ships),
                move(first, home.id, 1),
                move("nowhere", home.id, 1),
                move(home.id, "nowhere", 1),
                move(home.id, home.id, 1),
                move(home.id, first, 0),
            ]
        )
    )

    orders = ClaudeV0Player(client=client).get_orders(obs)
    _, _, _, _, infos = env.step({"p1": orders, "p2": []})

    assert infos["p1"]["order_errors"] == []
    assert orders, "the legal first order must survive"
    assert sum(o.ships for o in orders) <= home.ships
    assert sum(f.ships for f in env.game.fleets if f.owner == "p1") == sum(o.ships for o in orders)


# --- Criterion 4: API errors and malformed replies ----------------------------


@pytest.mark.parametrize("error", api_errors(), ids=lambda e: type(e).__name__)
def test_criterion_4_api_error_returns_no_orders_and_is_counted(error, caplog):
    player = ClaudeV0Player(client=FakeClient(error))

    with caplog.at_level(logging.WARNING):
        assert player.get_orders(observation()) == []

    assert player.usage_stats()["errors"] == 1
    assert any(record.levelno == logging.WARNING for record in caplog.records)


@pytest.mark.parametrize(
    "reply",
    [
        message([]),
        text_reply(),
        tool_reply({}),
        turn("send everything"),
    ],
    ids=["empty content", "text only", "empty payload", "orders not a list"],
)
def test_criterion_4_malformed_reply_returns_no_orders_and_is_counted(reply, caplog):
    # Twice: a reply without a tool block gets one nudge retry (scon-vbb.14).
    player = ClaudeV0Player(client=FakeClient(reply, reply))

    with caplog.at_level(logging.WARNING):
        assert player.get_orders(observation()) == []

    assert player.usage_stats()["errors"] == 1
    assert any(record.levelno == logging.WARNING for record in caplog.records)


def test_criterion_4_errors_accumulate_and_the_match_goes_on():
    client = FakeClient(
        anthropic.APIConnectionError(request=MagicMock()),
        text_reply(),
        text_reply(),  # the nudge retry
        turn([move("A", "C", 2)]),
    )
    player = ClaudeV0Player(client=client)

    results = [player.get_orders(observation(n)) for n in (3, 4, 5)]

    assert [sent(r) for r in results] == [[], [], [("A", "C", 2)]]
    assert player.usage_stats()["errors"] == 2


# --- Criterion 5: usage telemetry and the API key -----------------------------


def test_criterion_5_usage_stats_start_at_zero():
    assert ClaudeV0Player(client=FakeClient()).usage_stats() == dict.fromkeys(STAT_KEYS, 0)


def test_criterion_5_usage_stats_accumulate_across_turns():
    client = FakeClient(
        turn(tokens=usage(100, 20, cache_creation=900, cache_read=0)),
        turn(tokens=usage(110, 30, cache_creation=0, cache_read=900)),
        turn(tokens=Usage(input_tokens=5, output_tokens=7)),  # cache fields are None
    )
    player = ClaudeV0Player(client=client)

    for number in (3, 4, 5):
        player.get_orders(observation(number))

    assert player.usage_stats() == {
        "calls": 3,
        "errors": 0,
        "input_tokens": 215,
        "cache_creation_input_tokens": 900,
        "cache_read_input_tokens": 900,
        "output_tokens": 57,
    }


def test_criterion_5_tokens_of_a_reply_without_a_tool_block_are_counted():
    # The nudge retry (scon-vbb.14) is also text only and reports no tokens.
    client = FakeClient(text_reply(usage(40, 8, cache_read=900)), text_reply())
    player = ClaudeV0Player(client=client)

    player.get_orders(observation())

    assert player.usage_stats() == {
        "calls": 2,
        "errors": 1,
        "input_tokens": 40,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 900,
        "output_tokens": 8,
    }


@pytest.mark.parametrize("key", [None, ""], ids=["unset", "empty"])
def test_criterion_5_missing_api_key_without_a_client_is_a_value_error(key, monkeypatch):
    if key is not None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", key)

    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        ClaudeV0Player().get_orders(observation())


def test_criterion_5_missing_api_key_through_the_registry_is_a_value_error():
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        create_controller("claude:v0").get_orders(observation())


# --- Criterion 6: direct API key or injected client ---------------------------


def test_criterion_6_injected_client_needs_no_api_key():
    client = FakeClient(turn([move("A", "C", 1)]))

    assert sent(ClaudeV0Player(client=client).get_orders(observation())) == [("A", "C", 1)]


def test_criterion_6_api_key_builds_the_direct_anthropic_client(monkeypatch):
    client = FakeClient(turn([move("A", "C", 1)]))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(anthropic, "Anthropic", lambda *args, **kwargs: client)

    assert sent(ClaudeV0Player().get_orders(observation())) == [("A", "C", 1)]
    assert len(client.requests) == 1
