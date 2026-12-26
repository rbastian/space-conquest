"""Fatal errors still leave a complete timing record for the failed request."""

import time
from itertools import count

import pytest

from src.players.llm_v1_common import FatalProviderError
from tests import test_fatal_provider_errors_scon_sct as errors
from tests import test_llm_v1_telemetry_scon_1w2 as telemetry


@pytest.mark.parametrize("kind", telemetry.KINDS)
def test_fatal_call_keeps_elapsed_time_and_prior_tokens(kind, monkeypatch):
    error = getattr(errors, f"{kind.upper()}_FATAL")[0]
    player, _ = telemetry.make(kind, [*telemetry.script(kind, ["find_route"]), error])
    monkeypatch.setattr(time, "monotonic", count(1.0).__next__)

    with pytest.raises(FatalProviderError):
        player.get_orders(telemetry.claude_t.board())

    meta = player.last_turn_meta()
    first, failed = meta["call_usage"]
    assert meta["turn_seconds"] >= first["seconds"] + failed["seconds"] > 0
    for key in telemetry.TOKEN_KEYS[kind]:
        assert failed[key] == 0
        assert meta[key] == first[key]
