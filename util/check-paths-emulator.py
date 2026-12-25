"""Walk across screens in the running game along paths the walk model says
are open.

For every screen of the chosen chapters and every ordered pair of sides that
have a neighbour, this takes a path over plain ground from where the player
arrives on the first side to the second side, walks it cell by cell in the
nes-py emulator and walks off. It finds what the collision grid cannot show:
objects, enemies or scripts that stop the player.

When the player is stopped, the cell is marked and another open path is
tried (up to --tries times). A pair fails only if no open path is left.

Unlike check-edges-emulator.py the player really walks, so the crossing is
made the way the game makes it (by stepping into the outermost row or
column; see knowledge/systems/collision.md, section 6).

Works on the original ROM and on randomized ROMs (each ROM is checked
against its own nav bytes). Requires nes-py:  pip install nes-py

Usage:
    python util/check-paths-emulator.py --rom ROM.nes [--chapter N|all]
                                        [--screens LO:HI] [--tries N]
                                        [--out results.json]

Exit code 0 iff every pair that could be tried was walked to the neighbour
named by the nav byte.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from collections import Counter, deque
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_V2_SRC = _HERE.parent / "projects" / "TMOS_Randomizer_V2" / "src"
if str(_V2_SRC) not in sys.path:
    sys.path.insert(0, str(_V2_SRC))

# The emulator driver lives in the sibling script (its name has hyphens, so
# it cannot be imported the usual way).
_spec = importlib.util.spec_from_file_location("check_edges", _HERE / "check-edges-emulator.py")
edges = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(edges)

from tmos_randomizer.io.rom_reader import load_rom
from tmos_randomizer.logic.walkgraph import (
    DIRECTIONS,
    OPPOSITE,
    TYPE_SOLID,
    arrival_cells,
    exit_cells,
)

#: Movement types that are plain ground (no special terrain, no doorway).
PLAIN = frozenset({0, 1, 2, 4})
#: Event bytes of screens that can be walked: quiet ones, and 0x22, whose
#: "use the magic of Oprin" hint is dismissed with the A button.
WALKABLE_EVENTS = (0x00, 0x08, 0x40, 0x22)
STEP = {(0, 1): "right", (0, -1): "left", (1, 0): "down", (-1, 0): "up"}
#: First cell inside the screen for each exit cell of a side.
INWARD = {"up": (1, 0), "down": (-1, 0), "left": (0, 1), "right": (0, -1)}

WALKED = "walked the grid path and crossed to the neighbour"
AROUND = "crossed after going around something standing on the path"
NO_WAY = "NO WAY AROUND what stopped the player"
WRONG = "CROSSED TO ANOTHER SCREEN"
LEFT = "left the screen on the way (died or carried off)"
NO_ENTRY = "could not enter the screen"
NO_PATH = "no plain-ground path in the grid (not walked)"


def _interior(cell: tuple) -> bool:
    return 2 <= cell[0] < 11 and 1 <= cell[1] < 15


def find_path(types, starts, goals, blocked):
    """Shortest path over plain interior cells from any start to any goal."""
    for start in starts:
        prev = {start: None}
        queue = deque([start])
        while queue:
            cur = queue.popleft()
            if cur in goals:
                path = []
                while cur is not None:
                    path.append(cur)
                    cur = prev[cur]
                return path[::-1]
            for dr, dc in STEP:
                nxt = (cur[0] + dr, cur[1] + dc)
                if (
                    _interior(nxt)
                    and nxt not in prev
                    and nxt not in blocked
                    and types[nxt[0] * 16 + nxt[1]] in PLAIN
                ):
                    prev[nxt] = cur
                    queue.append(nxt)
    return None


def check_chapter(game, rom: bytes, world, number: int, lo: int, hi: int, tries: int):
    chapter = world.chapters[number]
    total = chapter.screen_count
    grid = edges._grid(rom, chapter)
    start = game.start
    start_grid = edges._grid(rom, world.chapters[1])[start]

    def teleport(target: int, facing: str) -> bool:
        game.env._restore()
        if target == start:
            return number == 1
        for d in sorted(DIRECTIONS, key=lambda x: x != facing):
            exits, arrivals = exit_cells(d), arrival_cells(OPPOSITE[d])
            for i in range(2, len(exits) - 2):
                r, c = exits[i]
                ar, ac = arrivals[i]
                if start_grid[r * 16 + c] != TYPE_SOLID and grid[target][ar * 16 + ac] != TYPE_SOLID:
                    game.place(r, c)
                    game.ram[edges.NAV_RAM[d]] = target
                    game.ram[edges.RAM_CHAPTER] = number - 1
                    if not game.walk_off(d) or game.screen() != target:
                        return False
                    game.settle()
                    return game.screen() == target
        return False

    def step(screen: int, cell: tuple, direction: str) -> bool:
        for _ in range(70):
            game.run(1, edges.BUTTON[direction])
            if game.screen() != screen:
                return False
            if game.cell() == cell:
                game.place(*cell)   # centre on the cell the game just let us into
                return True
        return False

    stat: Counter = Counter()
    rows = []
    for src in range(lo, min(hi, total)):
        screen = chapter.get_screen(src)
        if screen.event not in WALKABLE_EVENTS:
            continue
        types = grid[src]
        nav = {d: getattr(screen, f"screen_index_{d}") for d in DIRECTIONS}
        sides = [d for d in DIRECTIONS if 0 <= nav[d] < total and nav[d] != src]
        for enter in sides:
            for leave in sides:
                if enter == leave:
                    continue
                # Where the player stands after coming in (one cell in from
                # an edge column), and the cells from which they can step
                # out through the other side.
                starts = []
                for (r, c) in arrival_cells(enter):
                    cell = (r, c + INWARD[enter][1])
                    if types[r * 16 + c] in PLAIN and _interior(cell) and types[cell[0] * 16 + cell[1]] in PLAIN:
                        starts.append(cell)
                starts.sort(key=lambda cell: abs(cell[0] - 6) + abs(cell[1] - 7.5))
                goals = set()
                for (r, c) in exit_cells(leave):
                    cell = (r + INWARD[leave][0], c + INWARD[leave][1])
                    if types[r * 16 + c] in PLAIN and _interior(cell) and types[cell[0] * 16 + cell[1]] in PLAIN:
                        goals.add(cell)

                blocked: set = set()
                outcome = None
                for attempt in range(tries):
                    path = find_path(types, [s for s in starts if s not in blocked], goals - blocked, blocked)
                    if path is None:
                        outcome = NO_PATH if attempt == 0 else NO_WAY
                        break
                    first = STEP[(path[1][0] - path[0][0], path[1][1] - path[0][1])] if len(path) > 1 else leave
                    if not teleport(src, first):
                        outcome = NO_ENTRY
                        break
                    if screen.event not in edges.QUIET_EVENTS:
                        for _ in range(4):
                            game.tap(edges.A, 24)
                        game.run(20)
                    game.place(*path[0])
                    stopped = None
                    for here, there in zip(path, path[1:]):
                        if not step(src, there, STEP[(there[0] - here[0], there[1] - here[1])]):
                            stopped = there
                            break
                    if stopped is not None:
                        if game.screen() != src:
                            outcome = LEFT
                            continue
                        blocked.add(stopped)
                        outcome = None
                        continue
                    if not game.walk_off(leave, 60):
                        blocked.add(path[-1])
                        continue
                    if game.screen() != nav[leave]:
                        outcome = WRONG
                    else:
                        outcome = AROUND if blocked else WALKED
                    break
                else:
                    outcome = outcome or NO_WAY
                stat[outcome] += 1
                rows.append(dict(
                    chapter=number, screen=src, enter=enter, leave=leave,
                    result=outcome, stopped_at=sorted(blocked),
                ))
    return stat, rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--rom", required=True, help="ROM to run")
    parser.add_argument("--chapter", default="1", help="1-5 or 'all' (default: 1)")
    parser.add_argument("--screens", default="", help="LO:HI screen range (default: all)")
    parser.add_argument("--tries", type=int, default=10, help="paths to try per pair (default: 10)")
    parser.add_argument("--out", help="write per-pair results as JSON")
    args = parser.parse_args()

    try:
        import nes_py  # noqa: F401
    except ImportError:
        print("nes-py is not installed:  pip install nes-py", file=sys.stderr)
        return 2

    rom = Path(args.rom).read_bytes()
    world = load_rom(args.rom)
    numbers = sorted(world.chapters) if args.chapter == "all" else [int(args.chapter)]
    lo, hi = 0, 1 << 16
    if args.screens:
        a, b = args.screens.split(":")
        lo, hi = int(a, 0), int(b, 0)

    game = edges.Game(args.rom)
    if not game.boot():
        print("could not reach gameplay", file=sys.stderr)
        return 2
    game.env._backup()
    game.start = game.screen()

    bad = 0
    rows = []
    for number in numbers:
        stat, found = check_chapter(game, rom, world, number, lo, hi, args.tries)
        rows.extend(found)
        print(f"{args.rom}: chapter {number}")
        for key, count in sorted(stat.items()):
            print(f"  {count:5d}  {key}")
        for row in found:
            if row["result"] in (NO_WAY, WRONG):
                print(f"         screen {row['screen']:#04x} {row['enter']} -> {row['leave']}: "
                      f"{row['result']}, stopped at {row['stopped_at']}")
        bad += stat[NO_WAY] + stat[WRONG]
    if args.out:
        Path(args.out).write_text(json.dumps(rows))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
