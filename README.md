# Space Conquest

A turn-based 4X strategy game where players compete to capture each other's home stars through fleet management and combat.

## Prerequisites

- Python 3.10 or higher
- [uv](https://docs.astral.sh/uv/) package manager

## Setup

1. Install uv (if not already installed):
   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   ```

2. Install dependencies and create virtual environment:
   ```bash
   uv sync
   ```

## Running the Game

### Basic Usage

Start a human vs human game in text mode:
```bash
uv run game.py
```

Start a game with the terminal user interface (TUI):
```bash
uv run game.py --tui
```

### Additional Options

- `--seed N` - Use specific random seed for map generation (default: 42)
- `--load FILE` - Load a saved game from JSON file
- `--save FILE` - Save game to JSON file after completion

### Examples

```bash
# Human vs human with TUI
uv run game.py --tui

# Specific seed
uv run game.py --seed 12345

# Load a saved game
uv run game.py --load savegame.json

# Play and auto-save after
uv run game.py --save mygame.json
```

## Game Objective

Capture your opponent's home star to win!

## Controls

- In text mode: Follow the prompts to issue orders
- In TUI mode: Use the interactive terminal interface to manage your fleets
- Press `Ctrl+C` at any time to quit

## Lessons Loop

The v1 AI players can improve from reviewed past games.

1. Run games and log them, one JSONL file per game:
   ```bash
   uv run game.py --p1 claude:v1 --p2 bot:greedy --log-trajectory logs/game1.jsonl
   uv run python -m src.env.arena --a claude:v1 --b bot:greedy --trajectory-dir logs/arena
   ```
2. Review the finished games. This rewrites `lessons/space_conquest.md` and prints a diff:
   ```bash
   uv run python -m src.learn.reflect logs/arena/*.jsonl
   ```
   `--model` takes a Claude alias or ID (default `opus`, needs `ANTHROPIC_API_KEY`) or
   `openai:<model>` (needs `OPENAI_API_KEY`). `--lessons PATH` (or
   `$SPACE_CONQUEST_LESSONS`) picks another file; `--dry-run` only prints the diff.
3. Review the change with `git diff` and commit it if you agree. The command never runs git.
4. Play with the lessons by adding `:lessons` to a v1 spec, for example
   `claude:v1:lessons` or `openai:v1:sol:lessons`.
5. Check that they help with paired arena comparisons:
   ```bash
   uv run python -m src.env.arena --a claude:v1:lessons --b claude:v1 --num-seeds 10
   ```

## Running Tests

```bash
uv run pytest
```
