# SPEC.md – Space Conquest (Simplified 4X Game)

## 1. Overview
Two-player strategic space exploration and conquest game. Players expand from a Home Star, exploring and conquering NPC (neutral) stars to gather resources and build fleets. Victory is achieved by conquering the opponent’s Home Star.

Game emphasizes deterministic combat, fog-of-war intelligence, and simultaneous movement orders.

## 2. Map & Coordinates
- 12×10 grid (x ∈ [0..11], y ∈ [0..9]).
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

### Design Goals
1. **Fair starting positions** use the same placement rules for both players' home stars.
2. **Balanced economy**: Quadrants have equal total RU value (8 RU per quadrant)
3. **Strategic variety**: Exact star positions and RU assignments vary by seed
4. **Contested zones**: Border areas between quadrants create natural battlegrounds
5. **Replayability**: Trillions of unique map configurations despite balanced structure

## 4. Player Setup
Each player:
- Starts at a Class 4 Home Star (4 RU).
- Begins with **4 ships** at the Home Star.
- Controls a fog-of-war map:
  - `known_ru[star]` → `None | 1..4` (4 = Home Star)
  - `known_control[star]` → `me | opp | npc | none`

## 5. Data Model
### Star
```json
{
  "id": "A",
  "name": "Altair",
  "x": 2,
  "y": 6,
  "base_ru": 4,
  "owner": "p1",  // p1 | p2 | null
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
```json
{
  "id": "p1",
  "home_star": "A",
  "known_ru": {"A": 4, "D": 3},
  "known_control": {"A": "me", "P": "opp"}
}
```

## 6. Turn Structure

Each turn executes in 7 sequential phases, in this exact order: orders create fleets, movement, combat, rebellions, victory check, turn counter + 1, production. Players submit orders after seeing the results of the previous turn (combat, hyperspace losses, rebellions).

### Phase 1 – Process Orders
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
- For every star with opposing fleets:
  - Compare ship counts:
    - Higher number **wins**.
    - Lower number **loses all** (no retreat).
    - Winner loses `ceil(loser/2)` ships.
    - **Tie** → mutual destruction (both fleets = 0).
  - If winner survives and didn't own star, gains control.

**Combat Events:** All combat results are stored in `game.combats_last_turn` and displayed to players before they submit the next turn's orders.

### Phase 4 – Rebellions
Rebellions are rolled right after combat and BEFORE the victory check.
- For each star controlled by a player:
  - **Home stars are immune to rebellion** regardless of garrison strength
  - **For non-home stars**: If stationed ships < RU → 50% chance of rebellion
  - On 4–6 (d6), rebellion spawns RU rebel ships.
  - Resolve combat vs stationed ships (standard combat rules).
  - If rebels win, star reverts to NPC control with surviving rebel ships.
  - Rebellion events are stored in `game.rebellions_last_turn` and reported to the affected player in the next turn's observation (via `rebellions_last_turn` field).
- Every star that had a rebellion this turn (whatever its outcome) is recorded for Phase 7.

### Phase 5 – Victory Assessment
Runs after combat and rebellions.
- If a player wins combat at opponent's Home Star → **immediate victory**.
- If both capture enemy home stars on same turn → **draw**.
- **If victory occurs:** Game ends immediately. Production (Phase 7) is skipped.

### Phase 6 – Turn Counter
- The turn counter increases by 1 (after the victory check, before production).

### Phase 7 – Production
Runs after the victory check and the turn counter increment, and only if the game has no winner.
- For each controlled star that did NOT rebel this turn:
  - Home stars: Always produce +4 ships (immune to rebellion)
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

### Simultaneous Player Arrival at NPC Stars

When both players' fleets arrive at an NPC-controlled star on the same turn, combat is resolved in this sequence:

**Combat Sequence**:
1. **Player vs Player Combat** (First):
   - The two arriving fleets fight each other using standard PvP combat rules
   - Higher ship count wins, loser is eliminated
   - Winner loses `ceil(loser/2)` ships
   - Tie → mutual destruction, star becomes uncontrolled (no NPC combat)

2. **Winner vs NPC Combat** (Second):
   - If there's a PvP winner with surviving ships, they fight the NPC garrison
   - Standard NPC combat rules apply
   - Winner gains control of the star
   - If winner loses or ties with NPC, star remains/becomes NPC-controlled

**Rationale**: Players compete for the star first; the victor then faces the garrison.

**Example**:
```
P1: 3 ships arrive
P2: 4 ships arrive
NPC: 2 defenders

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
- Capture opponent’s Home Star by winning combat there.
- Immediate win; no need to hold it.
- Simultaneous captures = draw.

## 11. Object Model
- `Game` – orchestrates turns, RNG, serialization.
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
  "players": [...]
}
```

## 13. Testing Hooks
Unit tests must verify:
- Combat outcomes (including tie rule).
- Hyperspace loss applied before arrival.
- Rebellion trigger probability and resolution.
- Victory conditions.
- Fog-of-war updates on arrival.
- Deterministic setup given a seed.

## 14. Default Constants
| Constant | Value | Description |
|-----------|--------|-------------|
| GRID_X | 12 | Columns |
| GRID_Y | 10 | Rows |
| NUM_STARS | 18 | Total stars |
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
- Distance 11: 76.11% (maximum range on this board)

**Mechanical Clarification**:
The roll applies to the ENTIRE FLEET as a binary survival roll, not to individual ships. A fleet arrives with all of its ships or none of them, never with partial losses.

---
This specification provides all parameters and state models required for a Python implementation of the Space Conquest game engine and deterministic simulation.
