"""scon-rbh: the TUI map panel must show the whole board (14x12 in 3-4 seat games).

Interface assumed by these tests
--------------------------------
- No new names. The map widget is `app.map_panel` (id `map_container`) of
  `SpaceConquestTUI(game, "p1")`, driven with `App.run_test(size=...)`.
- Panel height = board height + 1 header row + 2 border rows: 15 for 14x12
  (3-4 seats), 13 for 12x10 (2 seats), in the normal layout (terminal height
  >= 40) and in the compact layout (terminal height < 40).
- "Visible" means the panel's laid-out region, clipped by its ancestors, still
  covers the panel's full height, and the rendered text of every panel line
  contains the row labels 0..board_height-1 (rows 10 and 11 for 14x12).
"""

import asyncio

import pytest

from src.engine.map_generator import generate_map
from src.interface.renderer import board_dimensions
from src.interface.tui_app import SpaceConquestTUI

NORMAL = (160, 50)
COMPACT = (160, 30)


async def open_panel(game, size):
    app = SpaceConquestTUI(game, "p1")
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        await pilot.pause()
        panel = app.map_panel
        compact = app.screen.has_class("compact")
        region, clip = app.screen._compositor.visible_widgets[panel]
        visible_h = region.intersection(clip).height
        text = ["".join(seg.text for seg in panel.render_line(y)) for y in range(panel.size.height)]
        return compact, panel.outer_size.height, visible_h, text


def row_labels(text):
    labels = set()
    for line in text:
        head = line[:2].strip()
        if head.isdigit():
            labels.add(int(head))
    return labels


@pytest.mark.parametrize("seats", [3, 4])
@pytest.mark.parametrize("size", [NORMAL, COMPACT], ids=["normal", "compact"])
def test_criterion_1_multiseat_map_panel_shows_all_12_rows(seats, size):
    game = generate_map(1876330053, num_players=seats)
    assert board_dimensions(game.stars) == (14, 12)
    compact, outer, visible, text = asyncio.run(open_panel(game, size))
    assert compact == (size == COMPACT)
    assert outer == 15
    assert visible == 15
    assert row_labels(text) == set(range(12))
    assert {10, 11} <= row_labels(text)


@pytest.mark.parametrize("size", [NORMAL, COMPACT], ids=["normal", "compact"])
def test_criterion_2_two_seat_map_panel_height_unchanged(size):
    game = generate_map(1876330053, num_players=2)
    assert board_dimensions(game.stars) == (12, 10)
    compact, outer, visible, text = asyncio.run(open_panel(game, size))
    assert compact == (size == COMPACT)
    assert outer == 13
    assert visible == 13
    assert row_labels(text) == set(range(10))
