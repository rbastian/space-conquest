"""Phase 2: Combat resolution.

This module handles pairwise star battles between 2-4 seats and the NPC
garrison (``resolve_star_battle``), and star ownership updates.
"""

import math
from dataclasses import dataclass

from ..models.game import Game
from ..models.star import Star


@dataclass
class CombatResult:
    """Result of a combat resolution.

    Attributes:
        winner: "attacker", "defender", or None (for tie)
        attacker_losses: Number of ships lost by attacker
        defender_losses: Number of ships lost by defender
        attacker_survivors: Number of ships remaining for attacker
        defender_survivors: Number of ships remaining for defender
    """

    winner: str | None
    attacker_losses: int
    defender_losses: int
    attacker_survivors: int
    defender_survivors: int


@dataclass
class CombatEvent:
    """Record of a combat that occurred.

    Attributes:
        star_id: ID of star where combat occurred
        star_name: Name of star where combat occurred
        combat_type: "npc" or "pvp"
        attacker: seat id ("p1".."p4")
        defender: seat id or "npc"
        attacker_ships: Initial attacker ship count
        defender_ships: Initial defender ship count
        winner: "attacker", "defender", or None (tie)
        attacker_survivors: Surviving attacker ships
        defender_survivors: Surviving defender ships
        attacker_losses: Attacker casualties
        defender_losses: Defender casualties
        control_before: Star owner before this duel (seat id, or None for NPC/uncontrolled)
        control_after: Star owner after this duel (None for NPC/uncontrolled)
        simultaneous: PvP duel at a star nobody controlled before the duel
        arriving_fleets: List of (owner, origin, distance) for fleets that arrived this turn
        last_duel: Final duel at this star in 3-4 seat games, always True for two seats
    """

    star_id: str
    star_name: str
    combat_type: str
    attacker: str
    defender: str
    attacker_ships: int
    defender_ships: int
    winner: str | None
    attacker_survivors: int
    defender_survivors: int
    attacker_losses: int
    defender_losses: int
    control_before: str | None
    control_after: str | None
    simultaneous: bool = False
    arriving_fleets: list[tuple[str, str, int]] | None = None
    last_duel: bool = True


@dataclass
class RebellionEvent:
    """Record of a rebellion that occurred.

    Attributes:
        star: Star ID where rebellion occurred
        star_name: Human-readable star name
        owner: Player who owned the star ("p1" or "p2")
        ru: Star's RU value
        garrison_before: Player's ships before rebellion
        rebel_ships: Rebel forces spawned (= RU)
        outcome: "lost" or "defended"
        garrison_after: Player's surviving ships
        rebel_survivors: Remaining rebel forces
    """

    star: str
    star_name: str
    owner: str
    ru: int
    garrison_before: int
    rebel_ships: int
    outcome: str
    garrison_after: int
    rebel_survivors: int


def resolve_combat(attacker_ships: int, defender_ships: int) -> CombatResult:
    """Resolve combat between two forces.

    Combat rules:
    - attacker_ships > defender_ships: attacker wins, loses ceil(defender/2)
    - attacker_ships < defender_ships: defender wins, loses ceil(attacker/2)
    - attacker_ships == defender_ships: tie, both eliminated

    Args:
        attacker_ships: Number of attacking ships
        defender_ships: Number of defending ships

    Returns:
        CombatResult with winner and casualties
    """
    if attacker_ships > defender_ships:
        # Attacker wins
        attacker_losses = math.ceil(defender_ships / 2)
        defender_losses = defender_ships
        return CombatResult(
            winner="attacker",
            attacker_losses=attacker_losses,
            defender_losses=defender_losses,
            attacker_survivors=attacker_ships - attacker_losses,
            defender_survivors=0,
        )
    elif defender_ships > attacker_ships:
        # Defender wins
        defender_losses = math.ceil(attacker_ships / 2)
        attacker_losses = attacker_ships
        return CombatResult(
            winner="defender",
            attacker_losses=attacker_losses,
            defender_losses=defender_losses,
            attacker_survivors=0,
            defender_survivors=defender_ships - defender_losses,
        )
    else:
        # Tie - mutual destruction
        return CombatResult(
            winner=None,
            attacker_losses=attacker_ships,
            defender_losses=defender_ships,
            attacker_survivors=0,
            defender_survivors=0,
        )


def process_combat(game: Game) -> tuple[Game, list[CombatEvent]]:
    """Execute Phase 2: Combat Resolution.

    Every star where more than one side is present fights one pairwise battle
    (``resolve_star_battle``): at a player-held or empty star the attackers
    fight the holder one at a time, largest first; at an NPC star the
    attackers fight each other first and the survivor fights the NPC. Seat
    order breaks ties. One CombatEvent is emitted per duel, in duel order.
    A star with a single side present passes to that side without a fight.

    Args:
        game: Current game state

    Returns:
        Tuple of (updated game state with combat resolved, list of combat events)
    """
    combat_events: list[CombatEvent] = []
    for star in game.stars:
        events = _resolve_star_combat(game, star)
        if game.num_players > 2 and events:
            # A duel winner can still face another fleet or the NPC garrison.
            for event in events[:-1]:
                event.last_duel = False
            # After a tie, a remaining seat may take the star without a duel.
            events[-1].control_after = star.owner
        combat_events.extend(events)
    return game, combat_events


def _resolve_star_combat(game: Game, star: Star) -> list[CombatEvent]:
    """Resolve the battle at one star and apply it to the star and loss counters.

    At an NPC star the seats present first fight each other (no holder), then
    the seat left fights the NPC garrison (``_resolve_npc_combat``); this is
    ``resolve_star_battle``'s NPC order, applied in two steps.
    """
    present = _present(game, star)
    if star.owner is None and star.npc_ships > 0:
        if not present:
            return []
        events = _resolve_seat_battle(game, star, None, 0, present) if len(present) > 1 else []
        npc_event = _resolve_npc_combat(game, star)
        if npc_event is not None:
            events.append(npc_event)
        return events

    if star.owner is not None and present.get(star.owner, 0) > 0:
        holder: str | None = star.owner
        holder_ships = present[star.owner]
    else:
        holder, holder_ships = None, 0
    attackers = {seat: ships for seat, ships in present.items() if seat != holder}
    return _resolve_seat_battle(game, star, holder, holder_ships, attackers)


def _present(game: Game, star: Star) -> dict[str, int]:
    """Seats with ships at ``star``, in seat order."""
    ships = {seat: star.stationed_ships.get(seat, 0) for seat in game.seats}
    return {seat: n for seat, n in ships.items() if n > 0}


def _resolve_seat_battle(
    game: Game, star: Star, holder: str | None, holder_ships: int, attackers: dict[str, int]
) -> list[CombatEvent]:
    """Fight the pairwise battle between seats at ``star`` and apply it."""
    outcome = resolve_star_battle(holder, holder_ships, attackers, game.seats)
    if not outcome.duels:
        # One side present: it holds the star. Nobody present: nothing changes.
        if outcome.survivor is not None:
            star.owner = outcome.survivor
        return []

    events: list[CombatEvent] = []
    owner = star.owner
    for duel in outcome.duels:
        result = duel.result
        control_before = owner
        if result.winner == "attacker":
            owner = duel.attacker
        elif result.winner == "defender":
            owner = duel.defender
        else:
            owner = None
        game.ships_lost_combat[duel.attacker] += result.attacker_losses
        game.ships_lost_combat[duel.defender] += result.defender_losses
        # The NPC still holds the star during PvP. Two-seat logs record the duel winner.
        control_after = None if game.num_players > 2 and star.npc_ships else owner
        events.append(_event(star, duel, control_before, control_after))

    # After a fight every seat's entry is written (0 unless it survived), as before.
    for seat in game.seats:
        star.stationed_ships[seat] = 0
    star.owner = outcome.survivor
    if outcome.survivor is not None:
        star.stationed_ships[outcome.survivor] = outcome.survivor_ships
    return events


def _resolve_npc_combat(game: Game, star: Star) -> CombatEvent | None:
    """Resolve the duel between the one seat left at an NPC star and its garrison.

    Returns None when no seat has ships there or the star has no NPC defenders.
    """
    present = _present(game, star)
    if not present or star.npc_ships <= 0:
        return None
    outcome = resolve_star_battle("npc", star.npc_ships, present, game.seats)
    duel = outcome.duels[-1]
    control_before = star.owner if game.num_players == 2 else None

    for seat in game.seats:
        star.stationed_ships[seat] = 0
    if outcome.survivor in (None, "npc"):
        star.owner = None
        star.npc_ships = outcome.survivor_ships
    else:
        star.owner = outcome.survivor
        star.npc_ships = 0
        star.stationed_ships[outcome.survivor] = outcome.survivor_ships
    game.ships_lost_combat[duel.attacker] += duel.result.attacker_losses
    return _event(star, duel, control_before, star.owner)


def _event(
    star: Star, duel: "Duel", control_before: str | None, control_after: str | None
) -> CombatEvent:
    """Build the CombatEvent of one duel."""
    result = duel.result
    is_npc = duel.defender == "npc"
    return CombatEvent(
        star_id=star.id,
        star_name=star.name,
        combat_type="npc" if is_npc else "pvp",
        attacker=duel.attacker,
        defender=duel.defender,
        attacker_ships=duel.attacker_ships,
        defender_ships=duel.defender_ships,
        winner=result.winner,
        attacker_survivors=result.attacker_survivors,
        defender_survivors=result.defender_survivors,
        attacker_losses=result.attacker_losses,
        defender_losses=result.defender_losses,
        control_before=control_before,
        control_after=control_after,
        simultaneous=not is_npc and control_before is None,
    )


# --- CONTRACT (scon-dfw): N-owner combat at one star --------------------------
# Written by the planner; the engine piece implements resolve_star_battle and
# makes process_combat use it. Other pieces only read CombatEvent dicts.


@dataclass(frozen=True)
class Duel:
    """One two-sided fight inside a star battle (today's resolve_combat rule).

    attacker / defender: seat ids, or "npc" for the NPC garrison (only ever the
    defender). attacker_ships / defender_ships: forces entering the duel.
    result: resolve_combat(attacker_ships, defender_ships).
    """

    attacker: str
    defender: str
    attacker_ships: int
    defender_ships: int
    result: CombatResult


@dataclass(frozen=True)
class BattleOutcome:
    """Result of every duel at one star.

    duels: in the order fought.
    survivor: the side left holding the star: a seat id, "npc", or None when
        everything was destroyed (or nobody was there).
    survivor_ships: ships left with the survivor (0 when survivor is None).
    """

    duels: tuple[Duel, ...]
    survivor: str | None
    survivor_ships: int


def resolve_star_battle(
    holder: str | None,
    holder_ships: int,
    attackers: dict[str, int],
    seat_order: tuple[str, ...] = ("p1", "p2", "p3", "p4"),
) -> BattleOutcome:
    """Resolve one star's battle, pairwise.

    holder: the star owner's seat (garrison ``holder_ships`` > 0), "npc" (NPC
        garrison ``holder_ships`` > 0), or None (no garrison).
    attackers: seat -> combined arriving force (> 0) of every OTHER owner
        present. Entries with 0 ships are ignored.

    Player holder (or None): attackers fight the holder one at a time, largest
    first, ties broken by ``seat_order``. Each duel is resolve_combat(attacker,
    holder); the winner becomes the holder for the next duel. If the holder is
    destroyed, or there was none, the largest remaining attacker (seat order on
    ties) becomes the holder without fighting and the rest fight it in order.

    Labels (2-player event compatibility): in a duel with a real holder the
    holder is the ``defender``. In a duel between two fresh sides (no holder,
    or the holder was just destroyed) the side earlier in ``seat_order`` is
    labelled ``attacker`` and the other ``defender``, as today's simultaneous
    arrival rule (p1 attacks p2). resolve_combat is symmetric, so labels never
    change ship counts.

    NPC holder (2-player compatibility, see the plan notes): the attackers
    first resolve among themselves exactly as above with no holder; then the
    surviving attacker, if any, fights the NPC (attacker = that seat,
    defender = "npc"). This is today's "PvP first, then winner vs NPC" order.

    With 2 owners this reproduces today's process_combat results exactly.
    """
    rank = {seat: i for i, seat in enumerate(seat_order)}
    queue = sorted(
        (seat for seat, ships in attackers.items() if ships > 0),
        key=lambda seat: (-attackers[seat], rank.get(seat, len(rank)), seat),
    )
    duels: list[Duel] = []

    def fight(
        current: str | None, ships: int, real: bool, order: list[str]
    ) -> tuple[str | None, int]:
        for seat in order:
            force = attackers[seat]
            if current is None:
                # Nobody holds: this side takes the star without a fight.
                current, ships, real = seat, force, False
                continue
            if real or rank.get(seat, len(rank)) < rank.get(current, len(rank)):
                att, dfn, att_ships, dfn_ships = seat, current, force, ships
            else:
                att, dfn, att_ships, dfn_ships = current, seat, ships, force
            result = resolve_combat(att_ships, dfn_ships)
            duels.append(Duel(att, dfn, att_ships, dfn_ships, result))
            if result.winner == "attacker":
                current, ships = att, result.attacker_survivors
            elif result.winner == "defender":
                current, ships = dfn, result.defender_survivors
            else:
                current, ships = None, 0
            real = current is not None
        return current, ships

    if holder == "npc" and holder_ships > 0:
        seat, ships = fight(None, 0, False, queue)
        if seat is None:
            return BattleOutcome(tuple(duels), "npc", holder_ships)
        result = resolve_combat(ships, holder_ships)
        duels.append(Duel(seat, "npc", ships, holder_ships, result))
        if result.winner == "attacker":
            return BattleOutcome(tuple(duels), seat, result.attacker_survivors)
        if result.winner == "defender":
            return BattleOutcome(tuple(duels), "npc", result.defender_survivors)
        return BattleOutcome(tuple(duels), None, 0)

    if holder is not None and holder != "npc" and holder_ships > 0:
        survivor, ships = fight(holder, holder_ships, True, queue)
    else:
        survivor, ships = fight(None, 0, False, queue)
    return BattleOutcome(tuple(duels), survivor, ships)
