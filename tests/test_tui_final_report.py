"""The final report must be readable even when it spans several screens."""

from tests.test_tui_single_app_scon_3r5 import Stub, duel_game, orchestrator, play


def test_scroll_through_final_turn_statistics_and_revealed_map(monkeypatch):
    game = duel_game()
    game.stars[1].x = 1
    runner = orchestrator(game, p2=Stub(), named=True)

    async def script(ui):
        await ui.human_turn(1)
        await ui.enter("move 40 from A to B")
        await ui.enter("done")
        await ui.until(lambda: "CONQUEST COMPLETE" in ui.screen(), "the victory report")
        assert "HOME STAR BATTLE at B" in ui.screen()
        assert "HOME STAR CAPTURED" in ui.screen()
        assert "Final Turn Production" in ui.screen()

        await ui.pilot.press("pagedown")
        await ui.until(lambda: "Total Ships Lost" in ui.screen(), "the last statistics row")
        await ui.pilot.press("end")
        # The captured home belongs to p1 and the unvisited NPC star reveals its RU.
        await ui.until(lambda: "@A @B .. .. .. .. 1C" in ui.screen(), "the revealed map")
        assert "controls: A, B" in ui.screen()
        await ui.pilot.press("home")
        await ui.until(lambda: "CONQUEST COMPLETE" in ui.screen(), "the top of the report")
        await ui.press_to_exit()

    play(monkeypatch, runner.run, script, size=(80, 24))
