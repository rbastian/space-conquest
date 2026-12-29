# SPEC.md – Space Conquest (Simplified 4X Game)

## 1. Overview
Strategic space exploration and conquest game for **2 to 4 players** (seats `p1`..`p4`). Seats expand from a Home Star each, exploring and conquering NPC (neutral) stars to gather resources and build fleets. A seat whose Home Star is captured is eliminated; the last seat standing wins. With 3 or 4 seats the players can also exchange free-text messages (§15).

Game emphasizes deterministic combat, fog-of-war intelligence, and simultaneous movement orders.

### Seats and board sizes
| Players | Seats | Grid | Stars | NPC stars |
|---------|-------|------|-------|-----------|
| 2 | `p1`, `p2` | 12×10 | 18 | 16 |
| 3 | `p1`..`p3` | 14×12 | 26 | 23 |
| 4 | `p1`..`p4` | 14×12 | 26 | 22 |

Seat order (`p1` < `p2` < `p3` < `p4`) breaks every tie (combat, listings). Sections 2–3 describe the 2-player board in detail; the 3–4 player board is described in §3, "3–4 player board". Everything else applies to every seat count unless stated otherwise.

## 2. Map & Coordinates
- 2 players: 12×10 grid (x ∈ [0..11], y ∈ [0..9]). 3–4 players: 14×12 grid (x ∈ [0..13], y ∈ [0..11]).
- One star per grid cell.
- Distance metric: **Chebyshev** (`max(|dx|, |dy|)`).
- Movement rate: 1 parsec/turn.
- Travel time = Chebyshev distance between origin and destination.
- Movement allowed from any controlled star to any other star (no range limit).
- Note: Diagonal movement costs the same as orthogonal movement, making all 8 directions economically equal.

## 3. Star Placement

### Overview
- Total stars: **18** (2 player home stars + 16 NPC stars)
- Star density: 15% (18 stars / 120 cells)
- Distribution method: **Balanced quadrant allocation** ensures fair strategic balance
- **Star IDs (A-P, R, S) are assigned randomly** using the game's RNG seed:
  - Shuffle the list ['A','B',...,'P','R','S'] using seeded RNG
  - Assign letters to stars in generation order (not coordinate order)
  - **Rationale**: Random assignment eliminates information leakage - letter codes reveal no strategic information about star location or importance
  - Maintains determinism: same seed always produces same letter assignments

### Quadrant Structure
The 12×10 board is divided into 4 equal quadrants to ensure balanced star distribution:

- **Q1 (Northwest)**: x ∈ [0,5], y ∈ [0,4] (30 cells)
- **Q2 (Northeast)**: x ∈ [6,11], y ∈ [0,4] (30 cells)
- **Q3 (Southwest)**: x ∈ [0,5], y ∈ [5,9] (30 cells)
- **Q4 (Southeast)**: x ∈ [6,11], y ∈ [5,9] (30 cells)

### Star Distribution by Quadrant
- **Q1 (Northwest)**: 4 NPC stars (8 RU total: {1,2,2,3})
- **Q2 (Northeast)**: 4 NPC stars (8 RU total: {1,2,2,3})
- **Q3 (Southwest)**: 4 NPC stars (8 RU total: {1,2,2,3})
- **Q4 (Southeast)**: 4 NPC stars (8 RU total: {1,2,2,3})
- **Home stars**: One player home star in Q1 corner, one in Q4 corner (randomly assigned)

**Rationale**:
- Balances expansion opportunities at the quadrant level
- All quadrants have the same star count and RU budget
- Neutral regions (Q2, Q3) create contested border zones
- Preserves randomness within quadrants for replayability

### Home Star Placement
- Two home stars placed in opposite corners of the board
- Corner assignment is **randomized per seed** for game variety:
  - Corner A (0,0): upper-left corner
  - Corner B (11,9): lower-right corner
  - Random assignment determines which player starts in which corner
- Each home star: **0–3 parsecs** (Chebyshev distance) from assigned corner
  - 16 possible cells within placement region
  - Exact position randomly selected within constraint (using seeded RNG)
- **Guaranteed separation**: ≥6 parsecs minimum between player home stars
- **Determinism**: Same seed produces same corner assignments and positions

### NPC Star Placement
- 16 NPC stars distributed across quadrants per allocation (Q1:4, Q2:4, Q3:4, Q4:4)
- **Within-quadrant placement**: Random selection of unoccupied cells within each quadrant
- The number of NPC stars within three parsecs of a home star varies with the generated positions.
- **Collision avoidance**: Stars never placed on occupied cells

### Resource Unit (RU) Distribution
- **Total NPC RU**: 32 (average 2 RU per star)
- **Balanced per quadrant**: Each quadrant has 4 NPC stars with {1, 2, 2, 3} = 8 RU total
- **Assignment**: RU values shuffled randomly within each quadrant (preserves local variance)
- The quadrant budgets balance total economic potential across the map.

### 3–4 player board
- **14x12** grid, **26 stars** with ids `A`..`Z` (all 26 letters, assigned randomly by the seed's RNG, like the 2-player ids). 3 players: 3 homes + 23 NPC stars; 4 players: 4 homes + 22 NPC stars.
- Quadrants are 7×6 cells; the NPC stars are spread over the four quadrants as evenly as possible (RU values 1–3, drawn from {1,2,2,3} repeated; NPC defenders = RU, as in the 2-player game).
- **One home per distinct corner** of the board (3 players use 3 of the 4 corners; which corners is random per seed). With `corners` placement each home lies 0–3 parsecs from its seat's corner.
- With `random` placement the homes are random cells that are pairwise ≥ **6 parsecs** apart; each seat's corner (`corner_assignments`) is then the nearest one in the closest distinct assignment.
- `corner_assignments` maps every seat to its corner. Home RU (4) and the starting 4 ships are as in the 2-player game.
- Every seat has its own RNG stream (`p1`, `p2` as before; `p3`, `p4` deterministic per game seed and distinct from any `p1`/`p2` stream).

### Design Goals
1. **Fair starting positions** use the same placement rules for every seat's home star.
2. **Balanced economy**: Quadrants have equal total RU value (8 RU per quadrant)
3. **Strategic variety**: Exact star positions and RU assignments vary by seed
4. **Contested zones**: Border areas between quadrants create natural battlegrounds
5. **Replayability**: Trillions of unique map configurations despite balanced structure

## 4. Player Setup
Each seat:
- Starts at a Class 4 Home Star (4 RU).
- Begins with **4 ships** at the Home Star.
- Controls a fog-of-war map:
  - `known_ru[star]` → `None | 1..4` (4 = Home Star)
  - `known_control[star]` → `me | opp | npc | none` (`opp` is any other seat; the observation also names it in `owner_seat`)

## 5. Data Model
### Star
```json
{
  "id": "A",
  "name": "Altair",
  "x": 2,
  "y": 6,
  "base_ru": 4,
  "owner": "p1",  // p1 | p2 | p3 | p4 | null
  "npc_ships": 0
}
```
### Fleet
```json
{
  "id": "p1-003",
  "owner": "p1",
  "ships": 3,
  "origin": "A",
  "dest": "F",
  "dist_remaining": 4
}
```
### Player
(`id` is any seat; `known_control` uses `opp` for every other seat.)
```json
{
  "id": "p1",
  "home_star": "A",
  "known_ru": {"A": 4, "D": 3},
  "known_control": {"A": "me", "P": "opp"}
}
```

### Game (multiplayer fields)
- `num_players` (2–4); `seats` = the first `num_players` of `p1..p4`.
- `eliminated`: seat → turn number of the combat phase that captured its home (empty when nobody fell).
- `living_seats()`: the seats not in `eliminated`, in seat order.
- `winner`: `null`, a seat id, or `"draw"`; `drawn_seats`: the seats that share a draw (seat order), `[]` otherwise.
- `eliminations_last_turn`: one `{"seat", "captor", "home_star", "turn"}` per seat eliminated this turn (public to every living seat).
- `message_log`: every accepted message, oldest first (§15). Saved with the game; older saves load as 2 players, empty log, nobody eliminated.

## 6. Turn Structure

Each turn executes in 7 sequential phases, in this exact order: orders create fleets, movement, combat, rebellions, victory check, turn counter + 1, production. Players submit orders after seeing the results of the previous turn (combat, hyperspace losses, rebellions).

### Phase 1 – Process Orders
- Messages (§15) are submitted just before this phase of the same turn.
- Orders of eliminated seats are ignored; only living seats are asked for orders.
- Players submit move orders (players see the results of the previous turn's resolution first):
```json
{"moves": [
  {"from": "A", "to": "F", "ships": 3},
  {"from": "A", "to": "D", "ships": 1}
]}
```
- **Order Validation Rules:**
  - **Over-commitment (strict):** If total ships from any star exceeds available ships, entire order set is rejected. No partial execution.
  - **Individual errors (lenient):** Invalid individual orders are skipped; remaining valid orders execute:
    - Non-existent stars (origin or destination)
    - Not owned origin star
    - Insufficient ships (after over-commitment check passes)
    - Same origin and destination
    - Invalid ship counts (≤0 or non-integer)
  - **Error handling:** Invalid orders never crash the game. Errors are logged in `game.order_errors` for player review.
  - **No retries:** Order validation occurs at execution time. Players cannot retry within the same turn.
- Valid orders create Fleet objects immediately; ships are deducted from the origin star and the fleets move in Phase 2 of this same turn.
- Ships in hyperspace cannot be recalled.

**Key Timing:** Orders are submitted after seeing the results of the previous turn, and are processed first in the turn. The new fleets take their first movement step in Phase 2, before combat in Phase 3. Ships ordered to move therefore do NOT defend their origin star this turn.

### Phase 2 – Fleet Movement
1. **Hyperspace Survival Roll (ALL-OR-NOTHING)**: Each hyperspace fleet rolls for survival:
   - The per-turn destruction chance depends on the journey's total distance (n log n scaling, see §8).
   - Failed roll: ENTIRE fleet is destroyed (all ships lost)
   - Passed roll: Fleet survives intact (0 ships lost)
   - Implementation: a random number in [0, 1) below the per-turn risk = fleet destroyed
   - **IMPORTANT**: This is NOT per-ship attrition. Either the entire fleet is lost or none of it is.
2. Surviving fleets reduce `dist_remaining` by 1.
3. Fleets with distance 0 **arrive** and merge with stationed ships at destination.
4. Upon arrival at unknown stars, reveal RU to that player.

**Key Timing:** Fleets created by this turn's orders (Phase 1) move in this same phase, so they depart before combat.

### Phase 3 – Combat Resolution
- Merge same-owner fleets at each star.
- Each star is resolved on its own, in pairwise duels. Every duel uses the same rule:
  - Compare ship counts: higher number **wins**, lower number **loses all** (no retreat).
  - Winner loses `ceil(loser/2)` ships.
  - **Tie** → mutual destruction (both sides = 0).
- A star with a single side present passes to that side without a fight.
- **Pairwise rule at a player-held or empty star** (every seat count; with 2 seats this is the original rule):
  1. The *holder* is the seat that owns the star and still has ships there. If nobody holds it (no owner, or the owner's ships left), there is no holder.
  2. The other seats present are the *attackers*. They fight the holder one at a time, **largest force first**; seat order breaks ties.
  3. Each duel is `resolve_combat(attacker, holder)`; the winner, with its survivors, becomes the holder for the next duel.
  4. If the holder is destroyed (or there was none), the largest remaining attacker holds without a fight, and the rest fight it in order.
  5. The seat left holding the star owns it afterwards; if everything is destroyed the star has no owner.
- **Event labels:** in a duel with a real holder the holder is the `defender`. In a duel between two fresh sides (no holder, or the holder was just destroyed) the seat earlier in seat order is the `attacker`, so with 2 seats `p1` attacks `p2`. Ship counts never depend on the labels.
- **NPC stars** follow their own order, see §7 (the seats fight each other first, the survivor then fights the NPC garrison).
- **Combat Events:** one record per duel, in duel order, in `game.combats_last_turn` (`star_id`, `star_name`, `combat_type` (`"npc"` for a duel against the NPC, else `"pvp"`), `attacker` (a seat id), `defender` (a seat id or `"npc"`), ships, survivors and losses of both sides, `winner`, `control_before` (the star's owner before that duel), `control_after`, `simultaneous` (a PvP duel at a star nobody controlled before it)). Ships lost in combat are counted per seat in `ships_lost_combat`. Results are displayed to players before they submit the next turn's orders.
- **Visibility:** a seat sees every duel record of each star where it fought in at least one duel this turn (as attacker or defender), and no other combat.

### Phase 4 – Rebellions
Rebellions are rolled right after combat and BEFORE the victory check.
- For each star controlled by a player:
  - **Home stars (of any seat) are immune to rebellion** regardless of garrison strength
  - **For non-home stars**: If stationed ships < RU → 50% chance of rebellion
  - On 4–6 (d6), rebellion spawns RU rebel ships.
  - Resolve combat vs stationed ships (standard combat rules).
  - If rebels win, star reverts to NPC control with surviving rebel ships.
  - Rebellion events are stored in `game.rebellions_last_turn` and reported to the affected player in the next turn's observation (via `rebellions_last_turn` field).
- Every star that had a rebellion this turn (whatever its outcome) is recorded for Phase 7.

### Phase 5 – Victory Assessment
Runs after combat and rebellions.
- **Elimination:** a living seat whose Home Star is owned by another seat is eliminated this turn (`eliminated[seat] = turn`). The captor keeps the home star. Elimination is recorded in `eliminations_last_turn`.
- **Winner:** if exactly one living seat is left, it wins (`winner = seat`).
- **Draw:** if every seat that was alive falls on the same turn, `winner = "draw"` and `drawn_seats` lists them (seat order). In a 2-player game a mutual home capture is therefore a draw.
- **The game goes on** when two or more seats are still alive. Then each eliminated seat is cleaned up: every other star it owned turns neutral and its garrison there becomes the NPC defenders (`npc_ships`); its fleets in flight are removed; any ships it still has at other stars are removed. From then on it owns no star and no fleet, its orders are ignored, and it gets no production.
- **No cleanup on the deciding turn:** when the turn produces a winner or a draw, the post-combat state is left as it is (so a 2-player final state is the same as it always was).
- **If victory occurs:** Game ends immediately. Production (Phase 7) is skipped.

### Phase 6 – Turn Counter
- The turn counter increases by 1 (after the victory check, before production).

### Phase 7 – Production
Runs after the victory check and the turn counter increment, and only if the game has no winner.
- For each controlled star that did NOT rebel this turn (eliminated seats own nothing and produce nothing):
  - Home stars (including a captured home star, which keeps producing for its captor): Always produce +4 ships (immune to rebellion)
  - Non-home stars: +RU ships
  - Ships spawn at that star and add to `stationed_ships`.
- A star that rebelled this turn produces NOTHING this turn, whether or not the rebels won. (A star that reverted to NPC control has no owner and so does not produce either.)

**Key Design:** Rebellions are checked BEFORE production. A star must not have rebelled to produce ships, so new ships can never prevent or fight in a rebellion rolled in the same turn.

## 7. NPC Rules
### NPC Combat
- When a fleet arrives at an NPC star, combat triggers.
- NPC defenders = RU ships.
- Player wins if their ships > NPC ships.
  - NPC destroyed.
  - Player loses `ceil(NPC/2)` ships.
  - Player gains control.
- If player < NPC → player destroyed; NPC loses `ceil(player/2)` ships.
- If equal → mutual destruction.
- NPCs do **not** rebuild or regenerate.

### Arrival of several seats at NPC Stars (the NPC-star order)

When fleets of two or more seats are at an NPC-controlled star on the same turn, combat is resolved in this sequence (this is the rule for every seat count; it is *not* "defender first" — the NPC garrison fights last):

**Combat Sequence**:
1. **Seat vs seat combat** (First):
   - The seats present fight each other pairwise with no holder: the largest force takes the star without a fight and the others fight it one at a time, largest first (seat order on ties); the winner of each duel carries its survivors on (see Phase 3).
   - Winner loses `ceil(loser/2)` ships
   - Tie → mutual destruction; if no seat is left, star stays NPC-controlled with its full garrison (no NPC combat)

2. **Survivor vs NPC Combat** (Second):
   - If a seat survived with surviving ships, they fight the NPC garrison
   - Standard NPC combat rules apply
   - Winner gains control of the star
   - If winner loses or ties with NPC, star remains/becomes NPC-controlled

**Rationale**: Players compete for the star first; the victor then faces the garrison. A single seat arriving at an NPC star fights only the garrison. The NPC duel is an event with `combat_type = "npc"`, the surviving seat as `attacker` and `"npc"` as `defender`.

**Example**:
```
P1: 3 ships arrive
P2: 4 ships arrive
NPC: 2 defenders
(P3, P4, if present: nobody arrives)

Phase 1 (PvP):
  3 vs 4 → P2 wins
  P2 losses: ceil(3/2) = 2 ships
  P2 survivors: 4 - 2 = 2 ships

Phase 2 (Winner vs NPC):
  2 vs 2 → Tie, mutual destruction
  Result: Star becomes NPC-controlled with 0 ships
```

### NPC Rebellions
- 50% chance per turn if stationed ships < RU.
- Rebellion spawns RU ships.
- Combat resolved normally.
- Star reverts to NPC if player loses.
- Players receive detailed rebellion reports (outcome, casualties, survivors) in their next turn's observation.

## 8. Random Events
- **Hyperspace Loss (Binary Survival):** Each fleet in transit rolls once per turn to be COMPLETELY DESTROYED (all ships lost). If the fleet survives the roll, it continues intact with 0 casualties. This is NOT per-ship attrition. The risk uses n log n scaling, where `distance` is the Chebyshev distance from origin to destination:
  - Cumulative risk for the journey: `R = min(0.02 × distance × log2(distance), 0.99)`, except `R = 0.02` when `distance = 1`.
  - Per-turn risk: `p = 1 - (1 - R)^(1/distance)`.
- **Rebellions:** 50% chance if under-defended.

## 9. Map Rendering (ASCII)
- Cell width: 2 chars.
- Empty space: `..`
- Star token: `<RU_or_?> + <Letter>` (e.g., `4A`, `?D`).
- Rows top to bottom, columns left to right.
- Each player renders their own map using `known_ru`.

Example:
```
.. .. ?A .. .. ?B .. .. ?C .. ..
.. 4D .. .. ?E .. .. .. ?F .. ..
.. .. .. ?G .. .. .. ?H .. .. ..
```

## 10. Victory Condition
- Capture another seat's Home Star by winning combat there; the owner is **eliminated** and you keep the home. No need to hold it afterwards.
- The **last living seat wins**. In a 3–4 player game the game continues after an elimination (cleanup in Phase 5) until one seat is left.
- If all living seats fall on the same turn it is a **draw** (`winner = "draw"`, `drawn_seats`); a 2-player simultaneous capture is a draw.
- If the turn limit (`max_turns`) is reached with no winner, the game is truncated (no winner, no draw).

## 11. Object Model
- `Game` – orchestrates turns, RNG, serialization, seats, eliminations and the message log.
- `Player` – manages orders, knowledge, fleets.
- `Star` – holds static info + dynamic ownership.
- `Fleet` – tracks ships in transit.

## 12. Serialization & Replay
- Game state should include RNG seed, turn, all stars, fleets, and player states.
- Deterministic playback supported via JSON:
```json
{
  "seed": 42,
  "turn": 7,
  "stars": [...],
  "fleets": [...],
  "players": [...],
  "num_players": 3,
  "eliminated": {},
  "drawn_seats": [],
  "eliminations_last_turn": [],
  "message_log": []
}
```

## 13. Testing Hooks
Unit tests must verify:
- Combat outcomes (including tie rule).
- Hyperspace loss applied before arrival.
- Rebellion trigger probability and resolution.
- Victory conditions, elimination and draws for 2–4 seats.
- Combat conservation per duel and the pairwise/NPC-star order.
- Private messages visible only to sender and recipient.
- Fog-of-war updates on arrival.
- Deterministic setup given a seed.

## 14. Default Constants
| Constant | Value | Description |
|-----------|--------|-------------|
| GRID_X | 12 (14 for 3–4 players) | Columns |
| GRID_Y | 10 (12 for 3–4 players) | Rows |
| NUM_STARS | 18 (26 for 3–4 players) | Total stars |
| MIN_PLAYERS / MAX_PLAYERS | 2 / 4 | Seats per game |
| RANDOM_HOME_MIN_DISTANCE | 6 | Minimum distance between homes with random placement |
| MAX_MESSAGE_CHARS | 500 | Longest accepted message text |
| HOME_RU | 4 | Home Star resource units |
| NPC_RU_RANGE | [1,3] | NPC resource unit range |
| HYPERSPACE_LOSS_BASE | 0.02 | Base constant of the n log n hyperspace loss formula (§8) |
| REBELLION_CHANCE | 0.5 | 50% if under-garrisoned |
| HOME_DISTANCE_RANGE | [0,3] | Allowed Chebyshev distance of each home star from its assigned corner |
| MOVE_RATE | 1 | Parsecs per turn |
| RNG_SEED_DEFAULT | 42 | Default seed for testing |

### Hyperspace Loss Design Rationale

Risk grows faster than distance (n log n), so a long journey is disproportionately riskier than a short one. This encourages waypoint stops and route planning.

**Cumulative fleet loss probability examples**:
- Distance 1: 2.00% (single hop)
- Distance 2: 4.00% (short hop)
- Distance 3: 9.51% (favorable for expansion)
- Distance 5: 23.22% (reasonable for contested stars)
- Distance 8: 48.00% (a heavy gamble)
- Distance 11: 76.11% (maximum range on the 12×10 board; the longest trip on the 14×12 board is distance 13)

**Mechanical Clarification**:
The roll applies to the ENTIRE FLEET as a binary survival roll, not to individual ships. A fleet arrives with all of its ships or none of them, never with partial losses.

## 15. Diplomacy and Rewards

### Messages (free-text diplomacy)
- Messages are offered to the players of 3–4 seat games; the engine itself accepts them for any seat count. A message is `{to, text}`: `to` is a seat id or `"all"` (a **broadcast** to every other living seat).
- Messages are submitted during turn T, before the orders phase, and are **delivered at the start of turn T+1**: they appear in the recipients' observation (`messages_received`) and the sender's (`messages_sent`).
- Limits per sender and turn: at most one message per recipient; a broadcast is the only message that turn. Text empty after stripping is rejected; text longer than **500 characters** is truncated to 500 (not rejected). A message to oneself, to a non-existent seat or to an eliminated seat is rejected, and an eliminated seat cannot send. Rejections are reported, never crash.
- **Privacy:** a private message is visible only to its sender and its recipient; a broadcast to its sender and every recipient. No other seat ever sees it. Eliminated seats are never a sender or recipient after they fall. Messages never touch the RNG streams.
- Promises are **not binding**: the engine enforces nothing a message says. Messages are recorded in the trajectory logs and the saved game.
- Public information for every seat: who is eliminated and when (`eliminated`, `eliminations_last_turn`), the number of players, and the seat list.

### Observations (fog of war with several seats)
- A seat sees a star's owner only on stars it owns or has visited (`owner` = `me` | `opponent` | `npc` | none, plus `owner_seat`, the owner's seat id when `owner` is `me` or `opponent`). Ship counts of other seats are never shown; fleets and events of other seats are not shown.

### Rewards (`GameEnv`)
- `step` returns one entry per seat alive at the **start** of the step. A seat eliminated in the step is terminated and leaves `agents`.
- Sparse rewards: **winner +1.0**; a seat eliminated this step **−1.0** (on its own turn), except seats that share a **draw**, who get **0.0**; every other seat 0.0.
- When the game ends (winner or draw) every seat of the step is terminated; when `max_turns` is reached without a winner the surviving seats are truncated (reward 0.0).
- Shaped rewards exist only for 2 players (a `ValueError` for 3–4 seats); 2-player rewards are unchanged.

---
This specification provides all parameters and state models required for a Python implementation of the Space Conquest game engine and deterministic simulation.
