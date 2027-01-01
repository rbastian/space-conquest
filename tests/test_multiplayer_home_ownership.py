"""Discovered homes can remain visible after their original seat falls."""

from src.env.observation import ObservedStar, PlayerObservation
from src.players.tactical import compute_tactical_summary


def test_neutral_home_still_accounts_for_corner_and_forward_star_sets_home_order():
    obs = PlayerObservation(
        turn=20,
        player_id="p1",
        home_star="A",
        winner=None,
        stars=(
            ObservedStar("A", "A", 1, 1, True, "me", 4, 10, True, owner_seat="p1"),
            ObservedStar("B", "B", 11, 1, True, "me", 2, 5, False, owner_seat="p1"),
            ObservedStar("C", "C", 12, 1, True, "opponent", 4, None, True, owner_seat="p2"),
            ObservedStar("D", "D", 1, 10, True, "opponent", 4, None, True, owner_seat="p3"),
            ObservedStar("E", "E", 12, 10, True, "npc", 4, None, True),
            ObservedStar("F", "F", 2, 2, False, None, None, None, False),
            ObservedStar("G", "G", 11, 10, False, None, None, None, False),
        ),
        fleets=(),
        combats_last_turn=[],
        rebellions_last_turn=[],
        hyperspace_losses_last_turn=[],
        order_errors=[],
        num_players=4,
        seats=("p1", "p2", "p3", "p4"),
        eliminated={"p4": 19},
    )
    summary = compute_tactical_summary(obs)
    assert summary["enemy_homes"] == [
        {"star_id": "C", "owner_seat": "p2"},
        {"star_id": "D", "owner_seat": "p3"},
    ]
    assert [c["star_id"] for c in summary["enemy_home_candidates"]] == ["F", "G"]
