# Multiplayer contract (scon-dfw)

This file fixes the interfaces between the pieces of epic scon-dfw (2-4 seats
with free-text diplomacy). The epic description is the design; this file says
which piece produces each value and what the consumers may assume. Code stubs:
`src/engine/seats.py`, `src/engine/diplomacy.py`, `src/engine/outcome.py`,
`resolve_star_battle` in `src/engine/combat.py`, `collect_outgoing_messages` in
`src/env/controller.py`. Contract tests: `tests/contract/`.

Pieces: **engine** (models, engine, utils, observation, controller hook,
GameEnv), **env** (arena, trajectory, reflect/digest, analysis), **players**
(LLM v1/v0 players and bots), **interface** (game.py, TUI, text mode, display,
server), **spec** (property suite and the engine spec).

## Two clarifications of the design (need rbastian's OK, see the plan)

1. **NPC stars keep today's order.** Today, when two players reach an NPC star
   together they fight each other first and the winner fights the NPC
   (`tests/test_combat.py::test_npc_combat_multiple_players`,
   `::test_sequential_combat_npc_then_player`). The design's "defender first"
   would make the NPC fight first, which breaks those tests and 2-player
   compatibility. Contract: at an NPC star the attackers resolve among
   themselves (largest first, seat order on ties, survivor holds), then the
   survivor fights the NPC. At player-held or empty stars the rule is the
   design's pairwise defender-first rule.
2. **No cleanup when the game ends.** Elimination cleanup (other stars turn
   neutral with their garrison as NPC defenders, fleets in flight removed) is
   applied only when at least two seats are still alive afterwards. On the turn
   that decides the game (a winner or a draw) the post-combat state is left as
   is, so a 2-player final state is byte-identical to today. `game.eliminated`
   and `game.eliminations_last_turn` are recorded in both cases.

## Engine -> everyone

* Seats, board, Game fields: `src/engine/seats.py` docstring.
* `generate_map(seed, home_placement="corners", num_players=2) -> Game`.
  num_players 2 is today's generator, byte for byte (same RNG draws). 3-4: a
  14x12 board, 26 stars with ids "A".."Z", one home per distinct corner
  (3 players use 3 of the 4 corners), homes within the existing
  home-to-corner distance rule, random placement keeps the minimum home
  separation pairwise. `game.corner_assignments` maps every seat to its corner.
  Other rules (home RU, NPC RU range, NPC defenders = RU) unchanged.
* Combat: `resolve_star_battle` (docstring). `process_combat` emits one
  `CombatEvent` (dict in `game.combats_last_turn`) per duel, in duel order, with
  the existing keys. `attacker` is a seat id; `defender` a seat id or `"npc"`;
  `combat_type` is `"npc"` for a duel against the NPC, else `"pvp"`.
  `control_before` is the star owner before the battle, `control_after` the
  owner after that duel. No new keys (2-player events stay byte-identical).
  The label `"combined"` is no longer produced (it was unreachable).
* Elimination, phase 3 (`check_victory` / `TurnExecutor.execute_phase_victory_check`):
  a seat whose home star is owned by another seat after combat is eliminated;
  the captor keeps the home; cleanup per clarification 2; `winner` is the last
  living seat; if every living seat falls in the same turn, `winner = "draw"`
  and `drawn_seats` lists them. A 2-player mutual capture is a draw as today.
* `TurnExecutor.execute_phase_orders(game, orders)` ignores orders of eliminated
  seats. Production skips eliminated seats (they own nothing after cleanup).
* Observation (`build_observation(game, seat)`), new fields, all defaulted so
  existing constructors keep working:
  * `PlayerObservation.num_players: int = 2`, `seats: tuple[str, ...] = ("p1", "p2")`,
    `eliminated: dict[str, int] = {}`, `eliminations_last_turn: list[dict] = []`,
    `messages_received: tuple[Message, ...] = ()`, `messages_sent: tuple[Message, ...] = ()`.
  * `ObservedStar.owner_seat: str | None = None`: the owner's seat id whenever
    `owner` is `"me"` or `"opponent"`, else None. `owner` keeps its values
    (`"me"`, `"opponent"`, `"npc"`, None) so 2-player consumers are unchanged.
  * Combat reports: a seat sees every duel record of a star where it fought in
    at least one duel this turn (group `combats_last_turn` by `star_id`).
  * `observation_to_dict` writes `messages_received` / `messages_sent` as lists
    of `message_to_dict(...)` and every other new field as plain JSON.
  * `identity_line(obs)` names every other seat ("Your opponents are A, B.") when
    `num_players >= 3`; the 2-player sentence is unchanged.
* `player_display_names(controllers, seed)` accepts 2-4 seats; 2-seat output is
  unchanged.
* `GameEnv(..., num_players: int = 2)`. `possible_agents == list(game.seats)`.
  `step(actions, messages: dict[str, list[OutgoingMessage]] | None = None)`:
  submits each living seat's messages (`submit_messages`) before the orders
  phase. Returned dicts (obs, rewards, terminations, truncations, infos) are
  keyed by every seat alive at the START of the step; a seat eliminated in the
  step gets reward -1.0 and terminated True, then leaves `env.agents`. Rewards:
  winner +1.0; eliminated -1.0 on its turn, except seats in a draw get 0.0;
  everyone else 0.0 in sparse mode. Shaped mode is defined only for 2 players
  (ValueError for N >= 3). 2-player rewards unchanged.
* Saves: `save_game`/`load_game` round-trip every new field; old saves load
  (2 players, empty log, nobody eliminated).

## Controllers -> turn loops

* Optional `pop_outgoing_messages() -> list[OutgoingMessage]` on a controller;
  loops call `collect_outgoing_messages(controller)` right after `get_orders`.
* Loops never call `get_orders` (or any other method except `close`) for an
  eliminated seat.

## Env piece

* `run_match(specs: dict[str, str], seed: int, max_turns: int = 150,
  home_placement="corners", trajectory_dir: Path | None = None) -> MultiMatchResult`
  in `src/env/arena.py` runs one game with 2-4 seats (`specs` keyed "p1".."pN").
  `MultiMatchResult` fields: `seed`, `specs`, `outcome: Outcome`, `turns`,
  `order_errors: dict[str, int]`, `usage: dict[str, dict]`. Existing `run_arena`
  (2-player A-vs-B) is unchanged.
* Trajectory: `TrajectoryLogger.log_messages(game_id, messages: Sequence[Message])`
  writes one record per message: `{"type": "message", "schema_version", "game_id",
  "turn": turn_sent, "sender", "recipients": [...], "broadcast", "text"}`.
  `run_match` logs each turn's accepted messages right after submitting them.
  `log_match_end` gains `outcome` (`{"winner", "draw", "eliminated", "truncated",
  "results"}`); `winner` keeps its meaning. `final_stats` covers every seat.
  Old logs (no message records, no outcome) still load and reflect.
* Reflect/digest: `digest.build_digest(records)` includes a "Messages" section
  with every message record (turn, sender, recipients, text) when there are any;
  `digest.star_names`/`player_names` cover all seats, so `validate_reply`
  rejects lessons that repeat star or player names taken from messages.

## Players piece

* v1 LLM players (claude/openai/gemini): when `obs.num_players >= 3` the
  request offers a `send_message` tool with input `{"to": "<seat id>" | "all",
  "text": str}`; each call is answered with a tool result and queued; the queue
  is returned and cleared by `pop_outgoing_messages()`. The system prompt then
  explains diplomacy, that promises are not binding, and that there are
  N-1 opponents. With 2 players requests are unchanged (existing tests).
* The user message of a turn shows the messages received this turn (sender
  and text) when there are any.
* The `:memory` event log records received and sent messages
  (`"msg from p2: ..."`, `"msg to all: ..."`).
* claude:v0 and the bots send nothing and must not crash on 3-4 seat
  observations (`owner == "opponent"` may now be any of several seats).

## Interface piece

* `game.py --p1 X --p2 Y [--p3 Z [--p4 W]]`; the number of seats given sets N
  (`--p4` without `--p3` exits with status 2 and prints
  `Error: --p4 requires --p3` to stderr). The orchestrator drives all living seats,
  harvests messages and submits them before the orders phase.
* Text mode and TUI: a `msg <seat|all> <text>` command queues a message for this
  turn (`CommandParser.parse_message(command) -> OutgoingMessage | None`;
  None when the command is not a message command; OrderParseError when it is
  malformed). Received messages are shown at the start of the next turn.
  Several human seats share one TUI in turn (hot-seat, no fog protection).
* Display/final statistics list every seat. The web server keeps working with
  2-4 seat games (shows all seats; no new multiplayer UI).

## Spec piece

* `tests/property/driver.canonical_state` adds the keys `num_players`,
  `eliminated`, `drawn_seats`, `eliminations_last_turn` and `message_log`
  (list of `message_to_dict`). The golden 2-player test compares only the keys
  recorded before the epic, so adding keys is safe; changing the existing ones
  is not.
* `driver.step_turn(game, orders, messages=None)` submits messages exactly as
  `GameEnv.step(actions, messages=...)` does, and drives every living seat.
* `strategies.new_games(seed=None, placement=None, num_players=None)` (None
  means 2..4), `played_games(max_turns, kind, num_players=None)`, and
  `turn_orders(game)` keyed by `game.living_seats()`. "Unknown star" orders must
  use ids that do not exist on the drawn map (A-Z all exist on a 26-star map).
* `specs/space_conquest_spec.md` describes seats, the 14x12/26-star board,
  pairwise combat (with the NPC-star order above), elimination, victory and
  draws, rewards and diplomacy as built.
