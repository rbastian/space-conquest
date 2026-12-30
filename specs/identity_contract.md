# Player identities contract (scon-hb2)

Players choose a title and a name before turn 1. This file is the interface the
five pieces build against. Stubs live in the files named below; each piece's
contract tests live in `tests/contract/test_identity_*_scon_hb2.py`.

Seat ids (`p1`..`p4`) and all engine behaviour are unchanged. Only names change.

## 1. Identity values (piece `core`, `src/utils/naming.py`)

```python
@dataclass(frozen=True)
class Identity:
    title: str  # cleaned, may be "" (LLM seats only); humans always have a title
    name: str  # cleaned, may be ""; never both empty
```

Constants (already final in the stub, every piece may import them):

| name | value | meaning |
|---|---|---|
| `TITLE_SUGGESTIONS` | Emperor, Empress, Grand Admiral, Admiral, Vice Admiral, Rear Admiral, Fleet Commander, Commodore, Warlord, Regent, Marshal | shown in the LLM and human prompts |
| `IDENTITY_PART_CAP` | 24 | max characters of title and of name, after cleaning |
| `DEFAULT_HUMAN_TITLE` | "Commander" | human title when the title answer is empty |
| `DEFAULT_LLM_TITLE` | "Admiral" | LLM fallback title (name = today's seeded surname) |

Functions:

- `clean_part(text: str) -> str` - remove every control character (Unicode
  category `Cc`, which includes `\n`, `\r`, `\t`) and U+2028/U+2029, then strip
  leading and trailing whitespace. Does not truncate.
- `human_identity(title: str, name: str) -> Identity` - clean both, truncate each
  to `IDENTITY_PART_CAP`; empty title becomes `DEFAULT_HUMAN_TITLE`.
  `human_identity("", "") == Identity("Commander", "")`.
- `parse_name_flag(text: str) -> Identity` - the `--pN-name` value: clean, split on
  the first run of whitespace; first word is the title, the rest (cleaned) the
  name; then `human_identity(title, rest)`. `"Emperor Vale"` ->
  `Identity("Emperor", "Vale")`; `"Warlord"` -> `Identity("Warlord", "")`;
  `"Grand Admiral Okoro"` -> `Identity("Grand", "Admiral Okoro")`.
- `llm_identity(pick: tuple[str, str] | None, seat: str, seed: int) -> Identity` -
  clean both parts of the raw pick. Falls back to
  `Identity(DEFAULT_LLM_TITLE, _surname(seat, seed))` when `pick` is None, when both
  cleaned parts are empty, or when either cleaned part is longer than the cap.
  (LLM answers are never truncated; over the cap means fallback.)
- `dedupe_identities(identities: Mapping[str, Identity]) -> dict[str, Identity]` -
  walk seats in seat order (`p1` < `p2` < ...). When a seat's `full_name` equals
  (case-insensitively) that of an earlier seat, append `" II"` to its name, or
  `" III"`, `" IV"` - the smallest numeral that makes it unique among the seats
  seen so far. The name is stripped after appending, so `Identity("Commander", "")`
  becomes `Identity("Commander", "II")`. The suffix may exceed the cap.
- `full_name(identity: Identity) -> str` - title and name joined by one space,
  empty parts skipped: `"Emperor Vale"`, `"Commander"`, `"Vale"`.
- `identity_label(seat: str, spec: str, identity: Identity) -> str` -
  `"<full_name> [<Model>] (P2)"` for LLM specs (provider `claude`, `gemini`,
  `openai`; `<Model>` is `_model_word(spec)`), `"<full_name> (P1)"` otherwise.
- `player_display_names(controllers, seed, identities=None) -> dict[str, str]` -
  existing function, new optional argument. A seat with an entry in `identities`
  gets `identity_label(...)`; every other seat (bots, games without identities)
  gets today's label unchanged.

### Resolving a game's identities

```python
def resolve_identities(
    specs: Mapping[str, str],            # seat -> controller spec, seat order
    seed: int,                           # for the LLM fallback surname
    *,
    controllers: Mapping[str, object] = {},   # seat -> LLM controller (choose_identity)
    ask_human: Callable[[str], tuple[str, str]] | None = None,  # seat -> raw (title, name)
    preset: Mapping[str, str] = {},      # seat -> raw --pN-name text
) -> NamingResult
```

Per seat, in seat order:

1. bot specs (`bot:*`): no identity, no call, `preset` ignored;
2. seat in `preset`: `parse_name_flag(preset[seat])`; no prompt, no LLM call;
3. human spec: `human_identity(*ask_human(seat))`, or `human_identity("", "")` when
   `ask_human` is None;
4. LLM spec (provider claude/gemini/openai): if `controllers[seat]` has a callable
   `choose_identity`, call `choose_identity(seat, len(specs))` exactly once; any
   `Exception` it raises counts as `None`. Then `llm_identity(pick, seat, seed)`.
   After a call, `meta[seat] = controller.last_turn_meta()` when that hook exists,
   else `None`. A controller without `choose_identity` gets the fallback, no meta.
5. any other spec: no identity.

Finally `dedupe_identities`. `KeyboardInterrupt` is not swallowed.

```python
@dataclass(frozen=True)
class NamingResult:
    identities: dict[str, Identity]  # human/LLM seats only, deduped
    meta: dict[str, dict[str, Any] | None]  # LLM seats that made the request
```

`identity_records(specs, seed, result) -> dict[str, dict[str, Any]]` builds the
trajectory form (section 4) for every seat in `result.identities`:
`{"title", "name", "label"}` plus `"meta"` for seats in `result.meta`.

## 2. Storage (piece `core`)

- `Game.identities: dict[str, Identity]` (`src/models/game.py`), default `{}`,
  `compare=False`. Empty means "no identities": every display falls back to today's
  derived names. Written by the runner before turn 1, read by display and
  observation. Never read by the engine.
- Save (`src/utils/serialization.py`): `"identities": {seat: {"title", "name"}}`.
  Load: missing key -> `{}`.
- `GameEnv(identities=...)` (`src/env/game_env.py`): new optional constructor
  argument, `dict[str, Identity] | None`; `reset()` copies it onto the new game like
  `controller_specs`.
- `build_observation` passes `game.identities` to `player_display_names`;
  `DisplayManager._get_display_name` and `seat_names` do the same. The LLM prompt
  identity line (`identity_line`) follows from `obs.display_names`.

## 3. LLM pre-game request (piece `llm`)

`ClaudeV1Player`, `GeminiV1Player`, `OpenAIV1Player` get

```python
def choose_identity(self, seat: str, num_players: int) -> tuple[str, str] | None
```

- one request through the player's existing client seam (`self._client`), using
  the `choose_identity` tool (`CHOOSE_IDENTITY_SPEC` in `llm_v1_common.py`,
  properties `title` and `name`, both strings) and the prompt from
  `build_identity_prompt(seat, num_players)`. The prompt lists
  `TITLE_SUGGESTIONS`, states the 24-character cap, and names no other seat's pick.
- returns the raw strings from the tool call (`parse_identity_payload(payload)`:
  `(title, name)` when payload is a dict whose `title` and `name` are strings - a
  missing key counts as `""`; otherwise `None`). No cleaning, no capping, no fallback:
  that is `llm_identity`'s job.
- returns `None` when the call fails for any reason (API error, timeout, no tool
  call, malformed payload). Never raises (except `KeyboardInterrupt`).
- counts in `usage_stats()` like a turn call (`calls`, tokens, `errors` on
  failure); afterwards `last_turn_meta()` describes this call alone (fresh
  `TurnTelemetry`, `calls == 1`, `tool_calls == {"choose_identity": 1}` on success).
- does not change the Plan, memory, or the turn prompts.

Bots and `claude:v0` have no `choose_identity`.

## 4. Trajectory and lessons (piece `logs`)

`TrajectoryLogger.log_match_start(..., display_names, identities=None)`: new
optional keyword. When given, the `match_start` record carries

```json
"identities": {"p1": {"title": "Fleet Commander", "name": "Rex", "label": "Fleet Commander Rex (P1)"},
               "p2": {"title": "Emperor", "name": "Vale", "label": "Emperor Vale [Sonnet] (P2)",
                      "meta": {"calls": 1, "input_tokens": 120, "...": "..."}}}
```

When omitted, the record is unchanged from today (no `identities` key).
`display_names` stays: the label of every seat, bots included.

`digest.player_names(records)` additionally returns, for every seat in
`match_start["identities"]`: the `name` (if non-empty) and the `title + " " + name`
(both non-empty). `reflect.run_reflect` keeps forbidding `ADMIRAL_SURNAMES`, and
through `player_names` the chosen names of every game it reviews. Titles alone
are not forbidden.

## 5. Human prompts (piece `prompts`)

- `HumanPlayer.ask_identity(self) -> tuple[str, str]` (text mode): prints the
  suggestions once, then `input("Title [Commander]: ")` and `input("Name: ")`;
  returns the two raw answers (`("", "")` for Enter twice). EOF counts as "".
- `TUISession.ask_identity(self, seat: str) -> tuple[str, str]`: called from the
  game thread like `human_orders`; the app shows the suggestions and the prompt
  `Title [Commander]:` in the terminal panel, then `Name:`, for that seat; an
  empty Enter is a valid answer. Returns the two raw answers. Quitting the app
  raises `KeyboardInterrupt` in the game thread, as `human_orders` does.
- Message lines show the sender label once: TUI
  `Message from <label> to you: "..."` and text mode `📨 <label> to all: "..."`
  (no trailing `(p3)`).

## 6. Runner (piece `runner`)

- `game.py`: flags `--p1-name` .. `--p4-name TEXT` (`--p3-name` needs `--p3`,
  likewise p4). For a new game (not `--load`), before match_start and turn 1:
  `resolve_identities(specs, seed, controllers=<LLM seats' controllers>,
  ask_human=<HumanPlayer.ask_identity or TUISession.ask_identity per seat>,
  preset=<flags>)`; store `result.identities` on the game; pass
  `identity_records(...)` to `log_match_start`. TUI: the prompt runs in the game
  thread inside the single app, one human seat at a time.
- Loaded games keep the identities they were saved with (possibly none) and make
  no naming request.
- `src/env/arena.py`: `run_match` and `_run_single_match` resolve identities for
  their LLM seats (no humans, no presets), pass them to `GameEnv(identities=...)`
  and log them.
- The web server is out of scope: it keeps default names.
