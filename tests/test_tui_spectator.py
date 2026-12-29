"""Spectators see fleet owners and one report per resolved turn."""

from textual.widgets import Static

from src.interface.tui_app import FleetsTable
from src.models.fleet import Fleet
from tests.test_tui_elimination_notice_scon_yw9 import (
    CAP,
    RAID_TURN,
    build,
    play_humans,
    run_tui,
)


def test_spectator_reports_and_fleets(monkeypatch):
    orch = build({"p1": "human", "p2": "raider", "p3": "idle"}, True, "p1", "p2")
    orch.game.fleets.extend(
        Fleet(f"{owner}-001", owner, ships, "A", "B", 12, None)
        for owner, ships in (("p2", 22), ("p3", 33))
    )
    tables = []
    update = Static.update

    def record(self, content="", *args, **kwargs):
        if isinstance(self, FleetsTable):
            tables.append(str(content))
        return update(self, content, *args, **kwargs)

    monkeypatch.setattr(Static, "update", record)

    async def script(app, pilot, rec):
        await play_humans(app, pilot, rec, {"p1"}, [])

    rec, _ = run_tui(monkeypatch, orch, script)
    assert any("p2" in t and "22" in t and "p3" in t and "33" in t for t in tables)
    assert any("CONQUEST COMPLETE" in w and "You have been eliminated" in w for w in rec.writes)
    for turn in range(RAID_TURN, CAP):
        assert rec.text().count(f"Turn {turn} results") == 1
