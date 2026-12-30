"""scon-sct: fail fast on fatal auth, billing and invalid-model API errors.

Interface assumed by these tests
--------------------------------
* `src.players.llm_v1_common.FatalProviderError` is a `RuntimeError` subclass.
* `claude:v1`, `openai:v1` and `gemini:v1` raise it from `get_orders(obs)` on a fatal
  provider error, `raise ... from exc` (so `__cause__` is the SDK error). The message
  names the player spec (`claude:v1`, `openai:v1`, `gemini:v1`), the turn
  (`turn <obs.turn>`) and carries the SDK error text. The player's error counter
  (`usage_stats()["errors"]`) is incremented before raising, and no further request
  is sent for that turn.
* Fatal: HTTP 401/402/403/404; Anthropic 400 whose message mentions `credit balance`
  or `billing`; OpenAI error code `insufficient_quota` / `billing_hard_limit_reached`
  (even on a 429 or 400); Gemini 400 `API_KEY_INVALID` or a billing message.
* Transient (unchanged): 429 rate limits that are not quota/billing, 500/503/529,
  connection errors and timeouts. They return `[]` and count one error.
* `src.env.arena.run_arena` lets `FatalProviderError` propagate (both controllers
  still closed, no turn after the failing one). `arena.main(argv)` prints the error
  to stderr, does not write `--json-out`, and returns 1.
* `game.GameOrchestrator._collect_player_orders` re-raises `FatalProviderError`
  (any other `Exception` is still turned into `[]`). `game.main()` (text and
  `--tui`) exits with a non-zero `SystemExit` code, prints the error to stderr,
  closes the controllers and does not write the `--save` file.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import anthropic
import httpx
import httpx2
import openai
import pytest
from google.genai import errors as gerrors

import game as game_module
from src.env import arena
from src.env.observation import PlayerObservation
from src.models.order import Order
from src.players import llm_v1_common as common
from src.players import registry
from src.players.claude_v1 import ClaudeV1Player
from src.players.gemini_v1 import GeminiV1Player
from src.players.llm_v1_common import FatalProviderError
from src.players.openai_v1 import OpenAIV1Player
from tests import test_claude_v1_scon_jsn_6 as claude_t
from tests import test_gemini_v1_scon_h19 as gemini_t
from tests import test_openai_v1_scon_6j7 as openai_t


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(registry, "_REGISTRY", dict(registry._REGISTRY))


def _resp(status: int) -> httpx2.Response:
    return httpx2.Response(status, request=httpx2.Request("POST", "https://example.invalid/v1"))


# --- Criterion 1: FatalProviderError exists and is raised ---------------------


def test_criterion_1_fatal_provider_error_is_a_runtime_error_in_common():
    assert issubclass(common.FatalProviderError, RuntimeError)
    assert FatalProviderError is common.FatalProviderError


def _anthropic(cls: type[anthropic.APIStatusError], status: int, msg: str, body: Any = None):
    return cls(msg, response=_resp(status), body=body)


CLAUDE_FATAL = [
    _anthropic(anthropic.AuthenticationError, 401, "invalid x-api-key"),
    _anthropic(anthropic.APIStatusError, 402, "payment required"),
    _anthropic(anthropic.PermissionDeniedError, 403, "permission denied"),
    _anthropic(anthropic.NotFoundError, 404, "model: claude-nope"),
    _anthropic(
        anthropic.BadRequestError,
        400,
        "Your credit balance is too low to access the Anthropic API.",
    ),
    _anthropic(anthropic.BadRequestError, 400, "Billing problem on this account"),
]
CLAUDE_TRANSIENT = [
    _anthropic(anthropic.RateLimitError, 429, "slow down"),
    _anthropic(anthropic.InternalServerError, 500, "oops"),
    _anthropic(anthropic.InternalServerError, 503, "unavailable"),
    _anthropic(anthropic.InternalServerError, 529, "overloaded"),
    anthropic.APIConnectionError(request=MagicMock()),
    anthropic.APITimeoutError(request=MagicMock()),
]


@pytest.mark.parametrize(
    "error", CLAUDE_FATAL, ids=lambda e: f"{type(e).__name__}-{e.message[:12]}"
)
@pytest.mark.parametrize("earlier", [0, 1], ids=["first-call", "mid-turn"])
def test_criterion_1_claude_v1_raises_fatal_error(error, earlier):
    client = claude_t.FakeClient(*[claude_t.route_call() for _ in range(earlier)], error)
    player = ClaudeV1Player(client=client)

    with pytest.raises(FatalProviderError, match=r"claude:v1.*turn 3") as info:
        player.get_orders(claude_t.board(turn=3))

    assert info.value.__cause__ is error
    assert error.message in str(info.value)
    assert len(client.requests) == earlier + 1
    assert player.usage_stats()["errors"] == 1


@pytest.mark.parametrize("error", CLAUDE_TRANSIENT, ids=lambda e: type(e).__name__)
def test_criterion_2_claude_v1_transient_error_returns_no_orders(error):
    client = claude_t.FakeClient(error)
    player = ClaudeV1Player(client=client)

    assert player.get_orders(claude_t.board()) == []
    assert player.usage_stats()["errors"] == 1


def _openai(cls: type[openai.APIStatusError], status: int, msg: str, code: str | None = None):
    body = {"message": msg, "code": code} if code else None
    return cls(msg, response=_resp(status), body=body)


OPENAI_FATAL = [
    _openai(openai.AuthenticationError, 401, "Incorrect API key provided"),
    _openai(openai.APIStatusError, 402, "payment required"),
    _openai(openai.PermissionDeniedError, 403, "no access"),
    _openai(openai.NotFoundError, 404, "The model does not exist"),
    _openai(openai.RateLimitError, 429, "You exceeded your current quota", "insufficient_quota"),
    _openai(openai.BadRequestError, 400, "quota gone", "insufficient_quota"),
    _openai(
        openai.BadRequestError,
        400,
        "Billing hard limit has been reached",
        "billing_hard_limit_reached",
    ),
]
OPENAI_TRANSIENT = [
    _openai(openai.RateLimitError, 429, "slow down", "rate_limit_exceeded"),
    _openai(openai.RateLimitError, 429, "slow down"),
    _openai(openai.InternalServerError, 500, "oops"),
    _openai(openai.InternalServerError, 503, "unavailable"),
    openai.APIConnectionError(request=MagicMock()),
    openai.APITimeoutError(request=MagicMock()),
]


@pytest.mark.parametrize(
    "error", OPENAI_FATAL, ids=lambda e: f"{type(e).__name__}-{e.code}-{e.message[:8]}"
)
@pytest.mark.parametrize("earlier", [0, 1], ids=["first-call", "mid-turn"])
def test_criterion_1_openai_v1_raises_fatal_error(error, earlier):
    client = openai_t.FakeOpenAI(*[openai_t.route() for _ in range(earlier)], error)
    player = OpenAIV1Player(client=client)

    with pytest.raises(FatalProviderError, match=r"openai:v1.*turn 3") as info:
        player.get_orders(openai_t.board(turn=3))

    assert info.value.__cause__ is error
    assert error.message in str(info.value)
    assert len(client.requests) == earlier + 1
    assert player.usage_stats()["errors"] == 1


@pytest.mark.parametrize("error", OPENAI_TRANSIENT, ids=lambda e: type(e).__name__)
def test_criterion_2_openai_v1_transient_error_returns_no_orders(error):
    client = openai_t.FakeOpenAI(error)
    player = OpenAIV1Player(client=client)

    assert player.get_orders(openai_t.board()) == []
    assert player.usage_stats()["errors"] == 1


def _gemini(cls: type[gerrors.APIError], code: int, msg: str, status: str, reason: str = ""):
    details = [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": reason}]
    payload = {"error": {"code": code, "message": msg, "status": status, "details": details}}
    return cls(code, payload)


GEMINI_FATAL = [
    _gemini(gerrors.ClientError, 401, "API keys are not supported", "UNAUTHENTICATED"),
    _gemini(gerrors.ClientError, 402, "payment required", "FAILED_PRECONDITION"),
    _gemini(gerrors.ClientError, 403, "permission denied", "PERMISSION_DENIED"),
    _gemini(gerrors.ClientError, 404, "model not found", "NOT_FOUND"),
    _gemini(
        gerrors.ClientError,
        400,
        "API key not valid. Please pass a valid API key.",
        "INVALID_ARGUMENT",
        "API_KEY_INVALID",
    ),
    _gemini(
        gerrors.ClientError,
        400,
        "Billing is disabled for this project.",
        "FAILED_PRECONDITION",
    ),
]
GEMINI_TRANSIENT = [
    _gemini(gerrors.ClientError, 429, "quota per minute", "RESOURCE_EXHAUSTED"),
    _gemini(gerrors.ServerError, 500, "internal", "INTERNAL"),
    _gemini(gerrors.ServerError, 503, "overloaded", "UNAVAILABLE"),
    httpx.ConnectError("down"),
    httpx.ReadTimeout("slow"),
]


@pytest.mark.parametrize("error", GEMINI_FATAL, ids=lambda e: f"{e.code}-{e.message[:12]}")
@pytest.mark.parametrize("earlier", [0, 1], ids=["first-call", "mid-turn"])
def test_criterion_1_gemini_v1_raises_fatal_error(error, earlier):
    client = gemini_t.FakeGemini(*[gemini_t.route() for _ in range(earlier)], error)
    player = GeminiV1Player(client=client)

    with pytest.raises(FatalProviderError, match=r"gemini:v1.*turn 3") as info:
        player.get_orders(gemini_t.board(turn=3))

    assert info.value.__cause__ is error
    assert len(client.requests) == earlier + 1
    assert player.usage_stats()["errors"] == 1


@pytest.mark.parametrize("error", GEMINI_TRANSIENT, ids=lambda e: type(e).__name__)
def test_criterion_2_gemini_v1_transient_error_returns_no_orders(error):
    client = gemini_t.FakeGemini(error)
    player = GeminiV1Player(client=client)

    assert player.get_orders(gemini_t.board()) == []
    assert player.usage_stats()["errors"] == 1


def test_criterion_2_malformed_model_output_is_still_transient_on_openai_and_gemini():
    p2 = OpenAIV1Player(client=openai_t.FakeOpenAI(ValueError("bad tool reply")))
    p3 = GeminiV1Player(client=gemini_t.FakeGemini(TypeError("bad tool reply")))

    assert p2.get_orders(openai_t.board()) == []
    assert p3.get_orders(gemini_t.board()) == []


# --- Shared helpers for arena / game.py ---------------------------------------


class _FatalController:
    """Raises FatalProviderError on `fail_turn`; records the lifecycle."""

    def __init__(self, log: list[Any], fail_turn: int = 2) -> None:
        self.log = log
        self.fail_turn = fail_turn

    def get_orders(self, obs: PlayerObservation) -> list[Order]:
        self.log.append(("orders", "fatal", obs.turn))
        if obs.turn >= self.fail_turn:
            raise FatalProviderError("claude:v1 fatal API error on turn 2: credit balance")
        return []

    def close(self) -> None:
        self.log.append(("close", "fatal"))


class _Watcher:
    def __init__(self, log: list[Any]) -> None:
        self.log = log

    def get_orders(self, obs: PlayerObservation) -> list[Order]:
        self.log.append(("orders", "watcher", obs.turn))
        return []

    def close(self) -> None:
        self.log.append(("close", "watcher"))


def _register(log: list[Any], fail_turn: int = 2) -> None:
    registry.register_controller("test:fatal", lambda spec, seed: _FatalController(log, fail_turn))
    registry.register_controller("test:watch", lambda spec, seed: _Watcher(log))


# --- Criterion 3: arena -------------------------------------------------------


def test_criterion_3_run_arena_propagates_fatal_error_and_closes_controllers():
    log: list[Any] = []
    _register(log)

    with pytest.raises(FatalProviderError, match="credit balance"):
        arena.run_arena("test:fatal", "test:watch", seeds=[1, 2, 3], max_turns=10)

    assert ("close", "fatal") in log
    assert ("close", "watcher") in log
    # Aborts at once: one match, no turn past the failing one, no second seed/seat.
    assert [e for e in log if e[:2] == ("orders", "fatal")][-1][2] == 2
    assert max(e[2] for e in log if e[0] == "orders") == 2
    assert sum(1 for e in log if e == ("close", "fatal")) == 1


def test_criterion_3_arena_main_exits_1_prints_error_and_writes_no_json(tmp_path, capsys):
    _register([])
    out = tmp_path / "report" / "out.json"

    code = arena.main(
        [
            "--a",
            "test:fatal",
            "--b",
            "test:watch",
            "--num-seeds",
            "2",
            "--max-turns",
            "10",
            "--json-out",
            str(out),
        ]
    )

    captured = capsys.readouterr()
    assert code == 1
    assert "credit balance" in captured.err
    assert "credit balance" not in captured.out
    assert not out.exists()
    assert not out.parent.exists() or not any(out.parent.iterdir())


def test_criterion_3_arena_main_still_succeeds_without_fatal_error(tmp_path):
    registry.register_controller("test:watch", lambda spec, seed: _Watcher([]))
    out = tmp_path / "out.json"

    code = arena.main(
        [
            "--a",
            "test:watch",
            "--b",
            "test:watch",
            "--num-seeds",
            "1",
            "--max-turns",
            "3",
            "--json-out",
            str(out),
        ]
    )

    assert code == 0
    assert out.exists()


# --- Criterion 4: game.py -----------------------------------------------------


def _orchestrator(first_exc: BaseException | None, *, tui: bool = False):
    from tests.test_game_orchestrator import create_simple_game

    class Raiser:
        player_id = "p1"

        def get_orders(self, game: Any, obs: Any = None) -> list[Order]:
            if first_exc is not None:
                raise first_exc
            return []

    p1, p2 = Raiser(), MagicMock()
    p2.get_orders = MagicMock(return_value=[])
    orch = game_module.GameOrchestrator(create_simple_game(), p1, p2, use_tui=tui)
    if tui:
        orch.tui = SimpleNamespace(  # ty: ignore[invalid-assignment]
            ai_orders=lambda g, name, choose: choose(),
            human_orders=lambda g, pid: [],
        )
        orch.controller_specs = {"p1": "x", "p2": "y"}
    return orch


@pytest.mark.parametrize("tui", [False, True], ids=["text", "tui"])
def test_criterion_4_collect_player_orders_does_not_swallow_fatal_error(tui):
    orch = _orchestrator(FatalProviderError("gemini:v1 fatal API error on turn 1: x"), tui=tui)

    with pytest.raises(FatalProviderError, match="gemini:v1"):
        orch._collect_player_orders({})


def test_criterion_4_collect_player_orders_still_swallows_ordinary_exceptions():
    orch = _orchestrator(RuntimeError("boom"))

    assert orch._collect_player_orders({})["p1"] == []


def _run_game_main(monkeypatch, argv: list[str]) -> None:
    monkeypatch.setattr(sys, "argv", ["game.py", *argv])
    game_module.main()


def test_criterion_4_game_main_text_mode_exits_nonzero_without_saving(
    monkeypatch, tmp_path, capsys
):
    log: list[Any] = []
    _register(log)
    save = tmp_path / "save.json"

    with pytest.raises(SystemExit) as info:
        _run_game_main(
            monkeypatch, ["--p1", "test:fatal", "--p2", "test:watch", "--save", str(save)]
        )

    captured = capsys.readouterr()
    assert info.value.code not in (0, None)
    assert "credit balance" in captured.err
    assert not save.exists()
    assert ("close", "fatal") in log
    assert ("close", "watcher") in log
    assert max(e[2] for e in log if e[0] == "orders") == 2


def test_criterion_4_game_main_tui_mode_exits_nonzero_without_saving(monkeypatch, tmp_path, capsys):
    import src.interface.tui_player as tui_player

    log: list[Any] = []
    _register(log)
    save = tmp_path / "save.json"

    class FakeSession:
        def __init__(self, game: Any, player_id: str, play: Any) -> None:
            self.play = play

        def run(self) -> None:
            self.play()  # the real session re-raises the game thread's error

        def ai_orders(self, game: Any, name: str, choose: Any) -> list[Order]:
            return choose()

        def human_orders(self, game: Any, player_id: str) -> list[Order]:
            return []

        def ask_identity(self, seat: str) -> tuple[str, str]:
            return ("", "")  # Enter twice: the default title (scon-hb2)

        def __getattr__(self, name: str) -> Any:
            return MagicMock()

    monkeypatch.setattr(tui_player, "TUISession", FakeSession)

    class FakeHuman:
        def __init__(self, player_id: str) -> None:
            self.player_id = player_id

    monkeypatch.setattr(tui_player, "TUIPlayer", FakeHuman)
    monkeypatch.setattr(game_module, "is_human_spec", lambda s: s == "human")

    with pytest.raises(SystemExit) as info:
        _run_game_main(
            monkeypatch,
            ["--tui", "--p1", "human", "--p2", "test:fatal", "--save", str(save)],
        )

    assert info.value.code not in (0, None)
    assert "credit balance" in capsys.readouterr().err
    assert not save.exists()
    assert ("close", "fatal") in log


def test_criterion_4_game_main_without_fatal_error_still_saves(monkeypatch, tmp_path):
    registry.register_controller("test:watch", lambda spec, seed: _Watcher([]))
    save = tmp_path / "save.json"

    monkeypatch.setattr(game_module, "MAX_TURNS", 2)
    try:
        _run_game_main(
            monkeypatch, ["--p1", "test:watch", "--p2", "test:watch", "--save", str(save)]
        )
    except SystemExit as exc:
        assert exc.code in (0, None)

    assert Path(save).exists()
