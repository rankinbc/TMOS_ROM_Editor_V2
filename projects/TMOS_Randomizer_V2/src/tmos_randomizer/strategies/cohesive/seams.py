"""Seam rule — when do two screens look and walk right side by side?

Measured on the vanilla game (1643 directional connections):

* horizontally, the last column of the left screen and the first column of
  the right screen have the *same* terrain class, cell for cell, on 91% of
  connections;
* vertically, the bottom row of the upper screen equals row 1 of the lower
  screen (the row the player stands on to walk up) on 94% of connections.

So that is the rule a *new* pairing has to meet (``clean``): openings meet
openings, walls meet walls, water meets water — and nobody can walk off an
edge into a solid tile. A pairing that does not meet it is still accepted
when it is cell-for-cell the seam the designers drew at that very map
position (``grandfathered``), which is what keeps the vanilla exceptions
(one-way ledges, cave mouths, town gates) usable.

A map position with nothing on one side (nav ``$FF``) only takes a screen
whose edge on that side is closed, or one that faced nothing there in
vanilla as well (``wall_ok``) — so no opening ever leads nowhere unless the
designers drew it that way.

Terrain classes come from the engine's own collision table (see
``logic.walkgraph``): solid, free, or one of the special types 3/5/6/7.
"""

from __future__ import annotations

from typing import Dict, List, Sequence, Tuple

from ...core.chapter import Chapter
from ...core.constants import NAV_BLOCKED
from ...logic.walkgraph import (
    COLS,
    DIRECTIONS,
    OPPOSITE,
    OPTIONAL_TYPES,
    ROWS,
    TYPE_SOLID,
    collision_types,
)

__all__ = [
    "FREE", "SOLID", "SeamProfile", "seam_profiles", "seam_mismatch",
    "clean_seam", "seam_ok", "seam_problems", "closed_side", "wall_ok",
]

FREE = 0
SOLID = 1

Line = Tuple[int, ...]
#: side -> the lines of mini-tiles that matter on that side.
SeamProfile = Dict[str, Tuple[Line, ...]]


def _cls(movement_type: int) -> int:
    if movement_type == TYPE_SOLID:
        return SOLID
    if movement_type in OPTIONAL_TYPES:
        return movement_type
    return FREE


def _profile(types: Sequence[int]) -> SeamProfile:
    def row(r: int) -> Line:
        return tuple(_cls(types[r * COLS + c]) for c in range(COLS))

    def col(c: int) -> Line:
        return tuple(_cls(types[r * COLS + c]) for r in range(ROWS))

    return {
        "right": (col(COLS - 1),),
        "left": (col(0),),
        # (arrival row when entered from below, exit row when walking down)
        "down": (row(ROWS - 2), row(ROWS - 1)),
        # (exit row when walking up, arrival row when entered from above)
        "up": (row(1), row(2)),
    }


def seam_profiles(chapter: Chapter, rom_data: bytes) -> Dict[int, SeamProfile]:
    """Seam profile of every screen of ``chapter`` (depends on tiles only)."""
    return {
        s.relative_index: _profile(
            collision_types(rom_data, s.top_tiles, s.bottom_tiles, s.datapointer)
        )
        for s in chapter
    }


def _walk_offs(exit_line: Line, arrival_line: Line) -> int:
    """Cells where, under some terrain model, the player can leave but the
    facing cell cannot be landed on."""
    return sum(
        1 for e, a in zip(exit_line, arrival_line)
        if not (e == SOLID or a == FREE or e == a)
    )


def seam_mismatch(direction: str, src: SeamProfile, dst: SeamProfile) -> int:
    """How many cells of the seam break the vanilla convention when walking
    ``direction`` from a screen with profile ``src`` into one with ``dst``
    (0 = a clean seam)."""
    if direction in ("right", "left"):
        mine, theirs = src[direction][0], dst[OPPOSITE[direction]][0]
        # Equal lines also rule out walking off into a solid cell either way.
        return sum(1 for x, y in zip(mine, theirs) if x != y)
    if direction == "down":
        upper_arrive, upper_exit = src["down"]
        lower_exit, lower_arrive = dst["up"]
    else:  # up: src is the lower screen
        upper_arrive, upper_exit = dst["down"]
        lower_exit, lower_arrive = src["up"]
    return max(
        sum(1 for x, y in zip(upper_exit, lower_exit) if x != y),
        _walk_offs(upper_exit, lower_arrive),
        _walk_offs(lower_exit, upper_arrive),
    )


def clean_seam(
    direction: str, src: SeamProfile, dst: SeamProfile, tolerance: int = 0
) -> bool:
    """Does this pairing meet the vanilla seam convention (allowing up to
    ``tolerance`` off cells)?"""
    return seam_mismatch(direction, src, dst) <= tolerance


def seam_ok(
    direction: str,
    src: SeamProfile,
    dst: SeamProfile,
    vanilla_src: SeamProfile,
    vanilla_dst: SeamProfile,
    tolerance: int = 0,
) -> bool:
    """A connection is acceptable when it is clean, or when it is exactly
    the seam vanilla has at this map position."""
    side = OPPOSITE[direction]
    if src[direction] == vanilla_src[direction] and dst[side] == vanilla_dst[side]:
        return True
    return clean_seam(direction, src, dst, tolerance)


#: index of the exit line inside each side's profile tuple
_EXIT_LINE = {"right": 0, "left": 0, "down": 1, "up": 0}


def closed_side(profile: SeamProfile, direction: str) -> bool:
    """No cell of this edge can be walked off under any terrain model."""
    return all(c == SOLID for c in profile[direction][_EXIT_LINE[direction]])


def wall_ok(direction: str, profile: SeamProfile, was_wall: bool) -> bool:
    """May a screen sit at a map position that has nothing on this side?
    Yes when its edge is closed, or when it faced nothing there in vanilla
    too (map borders: shoreline, cliff face, ...)."""
    return was_wall or closed_side(profile, direction)


def seam_problems(
    profiles: Dict[int, SeamProfile],
    nav_before: Dict[int, Dict[str, int]],
    screen_at: Dict[int, int],
    tolerance: int = 0,
) -> List[str]:
    """Every connection of the layout ``screen_at`` that breaks the seam
    rule. ``nav_before`` is the vanilla nav table (slot structure)."""
    total = len(nav_before)
    problems: List[str] = []
    for slot, dirs in nav_before.items():
        for d in DIRECTIONS:
            target = dirs[d]
            if target == NAV_BLOCKED:
                piece = screen_at[slot]
                if not wall_ok(d, profiles[piece], nav_before[piece][d] == NAV_BLOCKED):
                    problems.append(
                        f"seam 0x{piece:02X} -{d}-> nothing: an opening leads nowhere"
                    )
                continue
            if not (0 <= target < total):
                continue
            a, b = screen_at[slot], screen_at[target]
            if not seam_ok(
                d, profiles[a], profiles[b], profiles[slot], profiles[target],
                tolerance,
            ):
                problems.append(
                    f"seam 0x{a:02X} -{d}-> 0x{b:02X} does not line up"
                )
    return problems
