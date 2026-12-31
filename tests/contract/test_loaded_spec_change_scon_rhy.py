"""scon-rhy: a loaded game played with a different controller spec must not keep a
saved identity on a bot seat.

Interface assumed by these tests: the existing
``src.utils.naming.player_display_names(controllers, seed, identities)``; a seat whose
spec is a bot ("bot:greedy" / "bot:passive") is labelled "Greedy Bot (Pn)" /
"Passive Bot (Pn)" even when ``identities`` has an entry for it. Seats with
human/LLM specs keep using their identity as before.
"""

from src.utils.naming import Identity, player_display_names


def test_ac1_saved_llm_identity_on_greedy_bot_seat_shows_bot_name():
    names = player_display_names(
        {"p1": "human", "p2": "bot:greedy"},
        42,
        {"p1": Identity("Commander", ""), "p2": Identity("Emperor", "Vale")},
    )
    assert names == {"p1": "Commander (P1)", "p2": "Greedy Bot (P2)"}


def test_ac1_saved_identity_on_passive_bot_seat_shows_bot_name():
    names = player_display_names(
        {"p1": "bot:passive", "p2": "human"},
        7,
        {"p1": Identity("Emperor", "Vale"), "p2": Identity("Warlord", "Rex")},
    )
    assert names == {"p1": "Passive Bot (P1)", "p2": "Warlord Rex (P2)"}


def test_ac1_saved_human_identity_on_bot_seat_shows_bot_name():
    names = player_display_names(
        {"p1": "bot:greedy", "p2": "bot:passive"},
        42,
        {"p1": Identity("Commander", "Ann"), "p2": Identity("Admiral", "Zed")},
    )
    assert names == {"p1": "Greedy Bot (P1)", "p2": "Passive Bot (P2)"}


def test_ac1_identity_still_used_for_human_and_llm_seats():
    names = player_display_names(
        {"p1": "human", "p2": "claude:v1"},
        42,
        {"p1": Identity("Fleet Commander", "Rex"), "p2": Identity("Emperor", "Vale")},
    )
    assert names["p1"] == "Fleet Commander Rex (P1)"
    assert names["p2"].startswith("Emperor Vale [") and names["p2"].endswith("] (P2)")
