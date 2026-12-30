"""Exercise the human view before the first order request on a small terminal."""

import game
from tests.test_tui_single_app_scon_3r5 import Stub, orchestrator, play


def test_status_during_opening_ai_turn_and_final_screen(monkeypatch):
    monkeypatch.setattr(game, "MAX_TURNS", 1)
    opponent = Stub(gated=True)
    runner = orchestrator(p1=opponent, specs=("stub:first", "human"), named=True)

    async def script(ui):
        await ui.thinking()
        assert "Resources:" in await ui.reply("status")
        assert "Turn 1 - Commander (P2)" not in ui.terminal()
        opponent.move()
        await ui.human_turn(1, "p2")
        await ui.enter("done")
        await ui.until(lambda: "Press any key" in ui.screen(), "the exit prompt")
        screen = ui.screen()
        assert "Turn cap (1) reached" in screen
        assert "FINAL STATISTICS" in screen
        assert "Total Ships Lost" in screen
        await ui.press_to_exit("tab")

    play(monkeypatch, runner.run, script, size=(80, 24))
