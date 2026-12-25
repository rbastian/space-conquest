"""A human attacking Gemini should see both participants in the combat report.

Interface assumed by these tests: existing TerminalPanel.add_combat_report and
DisplayManager._format_combat_narrative(event, player_id, game); no new names.
Covers AC1 (title: defender named to attacker, success and failed attack) and AC2.
"""

from unittest.mock import Mock

from game import GameOrchestrator
from src.engine.combat import CombatEvent
from src.engine.map_generator import generate_map
from src.interface.display import DisplayManager
from src.interface.tui_app import TerminalPanel


def _game():
    return GameOrchestrator(
        generate_map(42), None, None, controller_specs={"p1": "gemini:v1", "p2": "human"}
    ).game


def test_human_attacking_gemini_sees_defender_name():
    game = _game()
    battle = CombatEvent(
        "B", "Rigel", "pvp", "p2", "p1", 10, 4, "attacker", 8, 0, 2, 4, "p1", "p2"
    )
    panel = Mock()
    TerminalPanel.add_combat_report(panel, battle, game, "p2")
    report = " ".join(call.args[0] for call in panel.write.call_args_list)
    assert "Commander (P2)" in report
    assert "Admiral Hydrogen " in report and "(P1)" in report


def test_ac1_failed_human_attack_on_gemini_names_defender():
    game = _game()
    battle = CombatEvent(
        "B", "Rigel", "pvp", "p2", "p1", 4, 10, "defender", 0, 7, 4, 3, "p1", "p1"
    )
    report = DisplayManager()._format_combat_narrative(battle, "p2", game)
    assert "Admiral Hydrogen " in report and "(P1)" in report
    assert "defending forces" not in report
