"""Check the walk graph's screen-edge model against the running game.

Boots a ROM in the nes-py emulator, and for every screen of the chosen
chapters and every side that has a neighbour:

  * compares the engine's live collision map (RAM $0500-$05BF) with the
    grid the randomizer builds from ROM;
  * puts the player on cells of the outermost row or column, walks off the
    edge, and checks that the game loads the screen named by the nav byte
    and places the player on the cell the model predicts - also where that
    cell is solid.

The player is written straight onto the edge cell. In play the crossing
happens as the player steps into that cell (knowledge/systems/collision.md,
section 6), so this checks where a crossing leads, not whether the edge cell
can be reached from inside the screen.

Works on the original ROM and on randomized ROMs (each ROM is checked
against its own nav bytes). Pass --vanilla to also report how many of the
edges tested were re-wired by the randomizer.

A fresh boot starts in chapter 1. Other chapters are reached by writing the
chapter number to RAM ($82) just before a screen transition: the engine then
loads the target screen from that chapter's table. Screens whose Event byte
opens a dialogue on entry freeze input; they are reported as "skipped".

Requires nes-py (not a project dependency):  pip install nes-py

Usage:
    python util/check-edges-emulator.py --rom ROM.nes [--vanilla ORIGINAL.nes]
                                        [--chapter N|all] [--screens LO:HI]
                                        [--out results.json]

Exit code 0 iff every testable crossing behaved as the model predicts.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

_V2_SRC = Path(__file__).resolve().parent.parent / "projects" / "TMOS_Randomizer_V2" / "src"
if str(_V2_SRC) not in sys.path:
    sys.path.insert(0, str(_V2_SRC))

from tmos_randomizer.io.rom_reader import load_rom
from tmos_randomizer.logic.walkgraph import (
    DIRECTIONS,
    MINITILE_ATTR_TABLE,
    OPPOSITE,
    TYPE_SOLID,
    arrival_cells,
    collision_types,
    exit_cells,
)

A, START = 1, 8
BUTTON = {"right": 128, "left": 64, "down": 32, "up": 16}
NAV_RAM = {"right": 0xB4, "left": 0xB5, "down": 0xB6, "up": 0xB7}
RAM_SCREEN, RAM_Y, RAM_X, RAM_CELL, RAM_MAP = 0xAB, 0x0602, 0x0603, 0x0605, 0x0500
RAM_CHAPTER = 0x82  # current chapter, 0-based
#: Event bytes that do not open a dialogue when the screen is entered.
QUIET_EVENTS = (0x00, 0x08, 0x40)


class Game:
    """Minimal driver: run frames, press buttons, read RAM."""

    def __init__(self, rom_path: str) -> None:
        from nes_py import NESEnv

        self.env = NESEnv(rom_path)
        self.env.reset()

    @property
    def ram(self):
        return self.env.ram

    def run(self, frames: int, buttons: int = 0) -> None:
        for _ in range(frames):
            self.env.step(buttons)

    def tap(self, button: int, wait: int) -> None:
        self.run(4, button)
        self.run(wait)

    def screen(self) -> int:
        return int(self.ram[RAM_SCREEN])

    def cell(self) -> tuple:
        pos = int(self.ram[RAM_CELL])
        return pos >> 4, pos & 15

    def boot(self) -> bool:
        """Title -> new game -> name entry -> intro text -> first screen."""
        self.run(120)
        for _ in range(6):
            self.tap(START, 56)
        for _ in range(4):
            self.tap(A, 20)
        self.tap(START, 60)
        for i in range(400):
            self.tap(A if i % 2 else START, 30)
            if self.screen() != 0 and any(int(x) for x in self.ram[0xB4:0xB8]):
                self.run(60)
                self.tap(A, 30)
                self.tap(A, 30)
                self.run(30)
                return True
        return False

    def place(self, row: int, col: int) -> None:
        self.ram[RAM_Y] = row * 16 + 8
        self.ram[RAM_X] = col * 16 + 8
        self.ram[RAM_CELL] = (row << 4) | col

    def settle(self, limit: int = 400) -> None:
        """Wait until the picture has been visible for a while (fade done)."""
        lit = 0
        for _ in range(limit):
            self.run(1)
            lit = lit + 1 if self.env.screen[:176].max() > 60 else 0
            if lit >= 24:
                return

    def walk_off(self, direction: str, limit: int = 48) -> bool:
        """Hold a direction until the game changes screen: the screen number
        changes, or (a screen that is its own neighbour) the player jumps to
        the far side."""
        before = self.screen()
        axis = 0 if direction in ("up", "down") else 1
        last = self.cell()[axis]
        for _ in range(limit):
            self.run(1, BUTTON[direction])
            if self.screen() != before:
                return True
            here = self.cell()[axis]
            if abs(here - last) > 4:
                return True
            last = here
        return False


def _grid(rom: bytes, chapter) -> dict:
    return {
        s.relative_index: collision_types(rom, s.top_tiles, s.bottom_tiles, s.datapointer)
        for s in chapter
    }


def check_chapter(game: Game, rom: bytes, world, vanilla_world, number: int,
                  lo: int, hi: int) -> tuple:
    """Run the check for one chapter. Returns (statistics, trials)."""
    chapter = world.chapters[number]
    vanilla = vanilla_world.chapters[number] if vanilla_world else None
    total = chapter.screen_count
    hi = min(hi, total)
    attr = rom[MINITILE_ATTR_TABLE: MINITILE_ATTR_TABLE + 256]
    grid = _grid(rom, chapter)
    start = game.start
    start_grid = _grid(rom, world.chapters[1])[start]

    def solid(screen: int, cell: tuple) -> bool:
        return grid[screen][cell[0] * 16 + cell[1]] == TYPE_SOLID

    def teleport(target: int, facing: str = "") -> bool:
        """Reload the first screen of the game, point one of its nav bytes at
        ``target`` (and the chapter byte at this chapter) and walk off that
        edge, so the game itself loads the target.

        ``facing``: arrive walking this way if possible. A player standing
        in column 15 who last walked right crosses to the right on the next
        step whatever is pressed, so a trial should arrive facing the way it
        is going to walk."""
        game.env._restore()
        if target == start:
            return number == 1
        for d in sorted(DIRECTIONS, key=lambda x: x != facing):
            exits, arrivals = exit_cells(d), arrival_cells(OPPOSITE[d])
            for i in range(2, len(exits) - 2):
                r, c = exits[i]
                if start_grid[r * 16 + c] != TYPE_SOLID and not solid(target, arrivals[i]):
                    game.place(r, c)
                    game.ram[NAV_RAM[d]] = target
                    game.ram[RAM_CHAPTER] = number - 1
                    if not game.walk_off(d) or game.screen() != target:
                        return False
                    game.settle()
                    return game.screen() == target
        return False

    stat: Counter = Counter()
    trials = []
    for src in range(lo, hi):
        screen = chapter.get_screen(src)
        if screen.event not in QUIET_EVENTS:
            stat["screens skipped (dialogue on entry)"] += 1
            continue
        if not teleport(src):
            stat["screens skipped (could not be entered)"] += 1
            continue
        stat["screens tested"] += 1
        live = tuple(attr[int(x)] >> 4 for x in game.ram[RAM_MAP: RAM_MAP + 192])
        stat["live map equals ROM grid" if live == grid[src] else "LIVE MAP DIFFERS"] += 1

        for d in DIRECTIONS:
            dst = getattr(screen, f"screen_index_{d}")
            if not 0 <= dst < total:
                continue
            exits, arrivals = exit_cells(d), arrival_cells(OPPOSITE[d])
            usable = [i for i, cell in enumerate(exits) if not solid(src, cell)]
            into_wall = [i for i in usable if solid(dst, arrivals[i])]
            clear = [i for i in usable if i not in into_wall]
            picks = into_wall[:3] + clear[:1] + clear[len(clear) // 2: len(clear) // 2 + 1]
            for i in dict.fromkeys(picks):
                if not teleport(src, d):
                    break
                game.place(*exits[i])
                crossed = game.walk_off(d)
                landed = game.cell()
                kind = "solid arrival" if i in into_wall else "free arrival"
                good = crossed and game.screen() == dst and landed == arrivals[i]
                rewired = (
                    vanilla is not None
                    and getattr(vanilla.get_screen(src), f"screen_index_{d}") != dst
                )
                stat[f"{kind}: {'as predicted' if good else 'MISMATCH'}"] += 1
                if rewired:
                    stat[f"re-wired edge: {'as predicted' if good else 'MISMATCH'}"] += 1
                trials.append(dict(
                    chapter=number, src=src, direction=d, dst=dst, exit=list(exits[i]),
                    predicted=list(arrivals[i]), kind=kind, crossed=crossed,
                    screen=game.screen(), landed=list(landed), rewired=bool(rewired),
                ))
    return stat, trials


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--rom", required=True, help="ROM to run")
    parser.add_argument("--vanilla", help="original ROM, to count re-wired edges")
    parser.add_argument("--chapter", default="1", help="1-5 or 'all' (default: 1)")
    parser.add_argument("--screens", default="", help="LO:HI screen range (default: all)")
    parser.add_argument("--out", help="write per-trial results as JSON")
    args = parser.parse_args()

    try:
        import nes_py  # noqa: F401
    except ImportError:
        print("nes-py is not installed:  pip install nes-py", file=sys.stderr)
        return 2

    rom = Path(args.rom).read_bytes()
    world = load_rom(args.rom)
    vanilla_world = load_rom(args.vanilla) if args.vanilla else None
    numbers = sorted(world.chapters) if args.chapter == "all" else [int(args.chapter)]
    lo, hi = 0, 1 << 16
    if args.screens:
        a, b = args.screens.split(":")
        lo, hi = int(a, 0), int(b, 0)

    game = Game(args.rom)
    if not game.boot():
        print("could not reach gameplay", file=sys.stderr)
        return 2
    game.env._backup()
    game.start = game.screen()

    bad = 0
    trials = []
    for number in numbers:
        stat, rows = check_chapter(game, rom, world, vanilla_world, number, lo, hi)
        trials.extend(rows)
        print(f"{args.rom}: chapter {number}")
        for key, count in sorted(stat.items()):
            print(f"  {count:5d}  {key}")
        bad += sum(count for key, count in stat.items() if "MISMATCH" in key or "DIFFERS" in key)
    if args.out:
        Path(args.out).write_text(json.dumps(trials))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
