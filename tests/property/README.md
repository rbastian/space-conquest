# Property-based tests (Hypothesis) — epic scon-b2j

Checks the invariants of `specs/space_conquest_spec.md` on random maps, seeds
and orders, after every phase and every turn.

## Layout and ownership

| File | Owner (child bead) | What it is |
|------|--------------------|------------|
| `conftest.py` | foundation | Registers and loads the Hypothesis profiles. |
| `strategies.py` | foundation | Shared strategies: seeds, games, orders. |
| `driver.py` | foundation | `step_turn` (one canonical turn with a snapshot after each phase), `canonical_state`, `total_ships`. |
| `test_contract_foundation.py` | planner (contract) | Pins the foundation interface. |
| `test_conservation_combat.py` | conservation | Ship ledger and combat properties. |
| `test_timing.py` | timing | Phase order, fleet timing, rebellions, production, victory. |
| `test_orders.py` | orders | Order validation properties. |
| `test_fog_persistence.py` | fog_persistence | Fog of war, determinism, save/load. |
| `test_contract_<group>.py` | planner (contract) | Pins each group's test names and runs them against a mutated engine. |
| `_contract_helpers.py` | planner (contract) | Helpers for the contract tests only. |

A group writes only its own `test_<group>.py`. Nobody but the foundation edits
`conftest.py`, `strategies.py` or `driver.py`; a group that needs another
helper keeps it private inside its own file.

## Seats (scon-dfw)

Every property runs for 2, 3 and 4 seats. `strategies.new_games(seed, placement,
num_players)` and `played_games(max_turns, kind, num_players)` take a strategy
for the seat count (`None` means 2..4); `turn_orders(game)` and `turn_messages(game)`
are keyed by `game.living_seats()`. `driver.step_turn(game, orders, messages=None)`
mirrors `GameEnv.step`, and `canonical_state` also holds `num_players`,
`eliminated`, `drawn_seats`, `eliminations_last_turn` and `message_log`.
`strategies.SEATS` stays `("p1", "p2")` for the 2-player golden tests; other
properties use `game.seats`. Star ids in "unknown star" orders are never on any
map (a 26-star map uses every letter A-Z).

## Profiles

`HYPOTHESIS_PROFILE` picks the profile; unset means `default`.

* `default` — used by `uv run pytest`. `max_examples` between 10 and 25,
  `derandomize=False` (fresh random examples on every run, so the gate keeps
  exploring), `database=None`, `deadline=None`, no `Phase.shrink` (a failure
  costs bounded time, both in the gate and in the mutation contract tests),
  `print_blob=True` (a failure prints the `@reproduce_failure` blob, which is
  how a random gate failure is reproduced), and the `too_slow`,
  `data_too_large` and `large_base_example` health checks suppressed.
* `deep` — `HYPOTHESIS_PROFILE=deep uv run pytest tests/property`.
  `max_examples >= 200`, `derandomize=False`, all phases including shrink,
  `deadline=None`, same suppressed health checks. Use it to hunt bugs and to
  get the minimal failing example for a bug bead.

### Time budget (default profile)

The whole property directory adds at most ~30 s to `uv run pytest`. Each
piece's share, measured as the wall time of its own files
(`test_<group>.py` plus `test_contract_<group>.py`):

| Piece | Budget |
|-------|--------|
| foundation | 3 s |
| conservation | 6 s |
| orders | 6 s |
| timing | 7 s |
| fog_persistence | 8 s |

Property tests never set `max_examples` themselves, so both profiles scale
them. A slow property draws fewer turns instead.

Property tests take **no pytest fixtures** (use `tempfile` for files), so the
contract tests can call them directly as plain functions.

## Planted-bug (mutation) contract tests must not flake

Each `test_contract_<group>.py` patches the engine with a planted bug and
requires the named property to fail under the default profile. Because the
default profile is randomized, a property must catch its planted bug in
(nearly) **every** example, not just in rare ones: build the situation the
bug needs into the property's own strategy (for example always include a
same-route split, an enemy arrival at a star being left, a combat with an odd
loser count) instead of hoping random play reaches it. Check it by running
the group's contract file 20 times in a row with no failure.

## Required properties

Each group module defines these module-level, no-argument `@given` tests
(pinned by its `test_contract_<group>.py`). A group may add more.

* conservation (`test_conservation_combat.py`): `test_ship_ledger_per_phase`,
  `test_combat_events_follow_spec`, `test_resolve_combat_rule`,
  `test_no_negative_or_shared_stars_after_combat`.
* timing (`test_timing.py`): `test_fleet_arrives_after_route_distance`,
  `test_movement_phase_postconditions`, `test_rebellion_and_production_rules`,
  `test_victory_and_turn_counter`, `test_departing_ships_never_defend_origin`,
  `test_seat_rng_independent_of_other_seat_orders`.
* orders (`test_orders.py`): `test_over_commitment_rejects_whole_set`,
  `test_lenient_individual_errors`, `test_malformed_orders_never_crash`,
  `test_orders_do_not_touch_other_seat`,
  `test_same_route_orders_merge_into_one_fleet`.
* fog_persistence (`test_fog_persistence.py`):
  `test_observation_reveals_only_known_info`,
  `test_observation_ignores_hidden_state`,
  `test_combat_reports_only_to_participants`,
  `test_same_seed_same_orders_same_game`, `test_save_load_round_trip`,
  `test_save_load_save_is_stable`, `test_save_load_mid_game_continuation`.

### The five properties added in review (rbastian)

1. **Same-route orders merge** (orders,
   `test_same_route_orders_merge_into_one_fleet`). Records today's behavior
   so any change is deliberate: after the orders phase, a seat's valid orders
   that share `(from_star, to_star)` produce exactly **one** new fleet per
   distinct route, in first-seen order of the route, with `ships` = the sum of
   that route's valid orders, `rationale` = the first non-`None` rationale
   among them, consecutive ids `"{seat}-{n:03d}"` from the seat's
   `fleet_counter` before the phase, and the submitted `Order` objects left
   unchanged. Invalid orders on that route (rejected individually) do not
   count toward the sum. Every example must contain at least one route given
   as two or more orders (split a drawn valid order).
2. **Combat reports only to participants** (fog_persistence,
   `test_combat_reports_only_to_participants`). After every turn, for each
   seat, `build_observation(game, seat).combats_last_turn` equals, in order and
   content, the entries of `game.combats_last_turn` that the seat took part
   in: `attacker == seat`, `defender == seat`, or `attacker == "combined"`
   (both seats attacked an NPC together). Also, every seat an event names
   (both seats for `"combined"`) had ships at that star in the `movement`
   snapshot. Write this oracle in the test; do not call
   `player_participated_in_combat` as the oracle (the planted bug patches it).
   Every example must contain at least one combat that only one seat is in.
3. **Seat RNG independence** (timing,
   `test_seat_rng_independent_of_other_seat_orders`). From the same game and
   the same orders for seat A, run one turn twice, changing only seat B's
   orders (no orders vs. a non-empty valid order list). Then in both runs:
   `seat_rng_states[A]` is equal in the `movement` snapshots, and A's
   hyperspace losses (fleet ids and ships) are equal; and if in the `combat`
   snapshots A owns the same set of stars, each with the same
   `stationed_ships[A]`, then A's rebellion events and A's
   `seat_rng_states` in the `rebellions` snapshots are equal too. Check both
   directions (A = p1 and A = p2). Every example must give B a non-empty
   order list in one of the two runs.
4. **Save, load, save is stable** (fog_persistence,
   `test_save_load_save_is_stable`). `save_game(g)` → `load_game` →
   `save_game` again: both files, parsed with `json.load`, are equal, except
   that each player's `visited_stars` is compared as a set (it is a set in the
   model, so its list order is not part of the content). Use `tempfile` paths
   (absolute), never the repo `state/` directory.
5. **Departing ships never defend their origin** (timing,
   `test_departing_ships_never_defend_origin`). Ships ordered out of a star
   leave in the orders phase, before that turn's combat: in the `orders`
   snapshot each origin's `stationed_ships[seat]` is lower by exactly the
   ships of the fleets launched from it; and in any combat event at an origin
   star that turn, the origin owner's ship count in the event
   (`attacker_ships` or `defender_ships`, whichever side the seat is) equals
   its stationed ships in the `movement` snapshot, never counting the
   departed ships. Every example must contain an enemy fleet that arrives at a
   star the same turn ships leave it (the property may build that state by
   appending a `Fleet(..., dist_remaining=1, rationale=None)` to a drawn
   game; give it an unused id).

## Randomness

Hypothesis draws the game seed (and the orders). The engine's own seeded
`game.seat_rng` decides hyperspace and rebellion outcomes. Properties must
hold for any outcome. Never stub or patch the RNG.

## Canonical turn

`driver.step_turn` runs exactly what `GameEnv.step` runs, in this order,
through the public `TurnExecutor` phase methods:

1. `orders` — `execute_phase_orders(game, orders)`
2. `movement` — `execute_phase_movement(game)`
3. `combat` — `execute_phase_combat(game, arrivals)`
4. `rebellions` — `execute_phase_rebellions(game)`
5. `victory` — `execute_phase_victory_check(game)`, then `game.turn += 1`
6. `production` — `execute_phase_production(game)`, only if `game.winner is None`

This is the engine's order (scon-s2g) and the suite treats it as canonical
(rbastian: the engine is right; the spec, which lists rebellions after
orders in §6 phase 5, is fixed in a separate bead). Do not file that ordering
as a bug, and do not write any property against the spec's order.

## When a property finds an engine bug

1. File a bug bead with the minimal failing example (shrink with the `deep`
   profile or `@reproduce_failure`).
2. Add an explicit test that reproduces the minimal case, marked
   `@pytest.mark.xfail(strict=True, reason="scon-XXX: <one line>")`.
3. Keep the property. Exclude only the failing region from it, as narrowly as
   possible (`assume(...)` or skipping one compared key), with a comment
   naming the bead id.
4. Never fix the engine inside a property bead.
