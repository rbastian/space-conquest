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

## Profiles

`HYPOTHESIS_PROFILE` picks the profile; unset means `default`.

* `default` — used by `uv run pytest`. `max_examples` between 10 and 25,
  `derandomize=True` (the gate is reproducible), `database=None`,
  `deadline=None`, no `Phase.shrink` (a failure costs bounded time, both in the
  gate and in the mutation contract tests), `print_blob=True`, and the
  `too_slow`, `data_too_large` and `large_base_example` health checks
  suppressed. The whole property directory adds at most ~30 s to
  `uv run pytest`: at most 3 s for the foundation, at most 6 s per group
  (its `test_<group>.py` plus its `test_contract_<group>.py`).
* `deep` — `HYPOTHESIS_PROFILE=deep uv run pytest tests/property`.
  `max_examples >= 200`, `derandomize=False`, all phases including shrink,
  `deadline=None`, same suppressed health checks. Use it to hunt bugs and to
  get the minimal failing example for a bug bead.

Property tests never set `max_examples` themselves, so both profiles scale
them. A slow property draws fewer turns instead.

Property tests take **no pytest fixtures** (use `tempfile` for files), so the
contract tests can call them directly as plain functions.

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

This is the engine's order (scon-s2g). Spec §6 lists rebellions after orders,
in phase 5; the engine runs them after combat. Do not file that ordering itself
as a bug; it is a question for rbastian.

## When a property finds an engine bug

1. File a bug bead with the minimal failing example (shrink with the `deep`
   profile or `@reproduce_failure`).
2. Add an explicit test that reproduces the minimal case, marked
   `@pytest.mark.xfail(strict=True, reason="scon-XXX: <one line>")`.
3. Keep the property. Exclude only the failing region from it, as narrowly as
   possible (`assume(...)` or skipping one compared key), with a comment
   naming the bead id.
4. Never fix the engine inside a property bead.
