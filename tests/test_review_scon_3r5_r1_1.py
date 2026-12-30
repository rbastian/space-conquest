"""Review proof for scon-3r5: the end of a --tui game must still report the deciding battle.

Works with one app per turn (base) and one app per match (this change): it looks at
both stdout and the text widgets of whatever end screen the app shows.
"""

from textual.widgets import Input, RichLog, Static

import game as game_cli
from src.interface.tui_app import SpaceConquestTUI
from src.models.game import Game
from src.models.player import Player
from src.models.star import Star


class Passive:
    def get_orders(self, obs):
        return []


def widget_text(app):
    texts = []
    for widget in app.screen.query("*"):
        if isinstance(widget, RichLog):
            texts.append("\n".join(line.text for line in widget.lines))
        elif isinstance(widget, Static):
            texts.append(str(widget.render()))
    return "\n".join(texts)


def test_game_end_reports_the_home_star_battle(monkeypatch, capsys):
    stars = [
        Star(
            id="A",
            name="Altair",
            x=0,
            y=0,
            base_ru=4,
            owner="p1",
            stationed_ships={"p1": 40},
            npc_ships=0,
        ),
        Star(
            id="B",
            name="Zubenel",
            x=1,
            y=1,
            base_ru=4,
            owner="p2",
            stationed_ships={"p2": 4},
            npc_ships=0,
        ),
    ]
    p1, p2 = Player(id="p1", home_star="A"), Player(id="p2", home_star="B")
    p1.visited_stars, p2.visited_stars = {"A"}, {"B"}
    match = Game(seed=1, turn=0, stars=stars, players={"p1": p1, "p2": p2}, fleets=[])
    monkeypatch.setattr(game_cli, "MAX_TURNS", 6)

    handled, end_screens = set(), []
    original_run = SpaceConquestTUI.run

    def run(self, *args, **kwargs):
        async def auto_pilot(pilot):
            async def enter(command):
                self.query_one("#command_input", Input).value = command
                await pilot.press("enter")

            for _ in range(400):
                await pilot.pause(0.05)
                if self._exit:
                    return
                shown = widget_text(self)
                if "CONQUEST COMPLETE" in shown:
                    end_screens.append(shown)
                    await pilot.press("x")
                    return
                log = "\n".join(line.text for line in self.terminal_panel.lines)
                for turn in range(1, 7):
                    if f"Turn {turn} - Commander (P1)" in log and turn not in handled:
                        handled.add(turn)
                        if turn == 1:
                            await enter("move 30 from A to B")
                            await pilot.pause()
                        await enter("done")
                        break
            self.exit()

        kwargs.update(headless=True, size=(160, 50), auto_pilot=auto_pilot)
        return original_run(self, *args, **kwargs)

    monkeypatch.setattr(SpaceConquestTUI, "run", run)

    runner = game_cli.GameOrchestrator(
        match,
        game_cli._build_seat("p1", "human", 1, True),
        game_cli.ControllerAdapter("p2", Passive()),
        use_tui=True,
        controller_specs={"p1": "human", "p2": "stub"},
        name_presets={"p1": "Commander"},  # as after Enter at both name prompts (scon-hb2)
    )
    final = runner.run()

    assert final.winner == "p1"
    shown = capsys.readouterr().out + "\n".join(end_screens)
    assert "CONQUEST COMPLETE" in shown
    assert "HOME STAR BATTLE" in shown, f"the deciding battle is never reported:\n{shown}"
