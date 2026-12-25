"""Engine-true walk graph.

Everything here is derived from the game's own data and code rather than
from a hand-collected tile list:

* **Collision** comes from the ROM's mini-tile attribute table (bank 4
  ``$99FB``, one byte per 16px mini-tile; the high nibble is the movement
  type the player-move routine at bank 5 ``$A970``/``$A9E9`` tests). A screen
  is 16 x 12 mini-tiles: each of the 8 x 6 map tiles expands to 2 x 2
  mini-tiles through the tile table at bank 4 ``$9AFB``.

  ==== =====================================================
  type meaning
  ==== =====================================================
  0    floor
  1,2,4  floor variants (engine returns "free")
  3,5,6,7  special terrain (water = 6, lava = 7, ...) — enterable by
       the engine but hazardous / item-gated, so each one is an
       optional "capability" of a :class:`WalkModel`
  8,9  stairway trigger tiles
  B    solid
  C+   doorway / passable
  ==== =====================================================

* **Edge walks** follow bank 5 ``$AD65``. The player crosses at the moment
  they would step into the outermost row or column, and lands on an
  *arrival line* of the neighbour (emulator-measured, 2026-12-25)::

      right : step into col 15 -> arrive col 0  (same row)
      left  : step into col 0  -> arrive col 15 (same row)
      down  : step into row 11 -> arrive row 2  (same col)
      up    : step into row 1  -> arrive row 10 (same col)

  With no neighbour on that side the step is refused. So rows 1 and 11 are
  never stood on (``WalkModel.edge_rows`` = False is this reading; True is
  the older one where they are ordinary rows, kept as a second opinion).
  Columns 0 and 15 are stood on only after arriving there; on every screen
  of the game each walkable cell in them has a walkable cell beside it or
  one further in, so treating them as ordinary cells gives the same graph.
  Row 0 is never entered at all.

* The transition (bank 5 ``$AE4E``) adds a fixed delta to the position
  byte and loads the neighbour — it does not test the arrival cell: a
  player who crosses facing a solid cell is placed inside it (confirmed in
  the emulator in all five chapters). ``WalkModel.embedded`` models what
  they can do from there: step or jump out to any free cell next to the
  arrival cell (or straight on through the far edge). Both settings are
  checked.

* A nav byte of ``$FE`` on the edge the player walks off is a building door
  (Content byte = UI command); ``$FF`` is an invisible wall.

The graph's nodes are ``(screen, region)`` pairs — a region being one
walkable area inside a screen, joined by steps and by jumps over a single
cell — so a screen split by a river or a locked door is correctly two
nodes, not one.

Sources: RETMOS disassembly (bank 4 $825A tile_collision_lookup, bank 5
$A970 / $A9E9 / $AD65 / $AE0B / $AE4E), randomizer_handoff.md section 1.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from itertools import combinations
from typing import Dict, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple

from ..core.chapter import Chapter
from ..core.constants import (
    CHAPTER_RESPAWN_SCREENS,
    NAV_BLOCKED,
    NAV_BUILDING_ENTRANCE,
    WARP_DEST_SLOTS_PER_GROUP,
    WARP_DEST_TABLE,
)
from ..core.worldscreen import WorldScreen
from ..validation.tiles.edges import build_tile_grid

__all__ = [
    "ROWS",
    "COLS",
    "DIRECTIONS",
    "OPPOSITE",
    "WalkModel",
    "ALL_MODELS",
    "STRICT_MODEL",
    "LENIENT_MODEL",
    "collision_types",
    "ScreenRegions",
    "screen_regions",
    "ChapterWalkGraph",
    "build_walk_graph",
    "exit_cells",
    "arrival_cells",
    "landing_regions",
    "is_stair_event",
    "exit_position_cell",
]

# Bank 4 lives at file offset 0x10010 (16-byte iNES header + 4 x 16KB).
_BANK4_FILE = 0x10010
MINITILE_ATTR_TABLE = _BANK4_FILE + (0x99FB - 0x8000)   # 1 byte / mini-tile
TILE_TABLE = _BANK4_FILE + (0x9AFB - 0x8000)            # 4 mini-tiles / tile

ROWS = 12
COLS = 16
_CELLS = ROWS * COLS

DIRECTIONS: Tuple[str, ...] = ("right", "left", "down", "up")
OPPOSITE: Dict[str, str] = {
    "right": "left", "left": "right", "down": "up", "up": "down",
}

TYPE_SOLID = 0x0B
TYPE_DOORWAY = 0x0C
TYPE_STAIRS = frozenset({0x08, 0x09})
#: Special terrain types the engine lets the player enter but which are
#: hazardous or item-gated. Each is an optional capability of a WalkModel.
OPTIONAL_TYPES: Tuple[int, ...] = (0x03, 0x05, 0x06, 0x07)
_ALWAYS_FREE = frozenset(
    t for t in range(16) if t != TYPE_SOLID and t not in OPTIONAL_TYPES
)


@dataclass(frozen=True)
class WalkModel:
    """One set of assumptions about what the player can walk on.

    ``extra``     special terrain types that count as walkable.
    ``embedded``  whether walking off an edge into a non-walkable arrival
                  cell still lets the player in (see module docstring).
    ``edge_rows`` whether the top and bottom rows (1 and 11) can be stood
                  on. In the engine they cannot: stepping into one crosses
                  to the neighbour at once (emulator, 2026-12-25), so a
                  player never walks sideways along them. ``True`` is the
                  older, more generous reading, kept as a second opinion.
    ``jumps``     whether a jump over a single cell joins two areas. It
                  does where measured (chapter 1, emulator); ``False`` is
                  the reading where it does not, kept because the jump was
                  not measured in the other chapters.
    """

    extra: FrozenSet[int] = frozenset()
    embedded: bool = False
    edge_rows: bool = True
    jumps: bool = True

    @property
    def free_types(self) -> FrozenSet[int]:
        return _ALWAYS_FREE | self.extra

    @property
    def name(self) -> str:
        base = "strict" if not self.extra else (
            "+" + "".join(f"{t:X}" for t in sorted(self.extra))
        )
        return (
            base
            + ("~embedded" if self.embedded else "")
            + ("" if self.edge_rows else "~triggerrows")
            + ("" if self.jumps else "~nojump")
        )


#: Every combination of optional terrain, with and without embedded
#: landings, under three readings of movement (see below). A layout that
#: preserves the walk graph under ALL of them preserves it no matter which
#: specials are really passable, which item unlocks them, or how the engine
#: treats a blocked arrival cell.
ALL_MODELS: Tuple[WalkModel, ...] = tuple(
    WalkModel(frozenset(combo), embedded, edge_rows, jumps)
    # (edge rows walkable, jumps) is the first reading; (trigger rows,
    # jumps) is what the emulator shows; (trigger rows, no jumps) is the
    # finest: the fewest connections inside a screen.
    for edge_rows, jumps in ((True, True), (False, True), (False, False))
    for embedded in (False, True)
    for n in range(len(OPTIONAL_TYPES) + 1)
    for combo in combinations(OPTIONAL_TYPES, n)
)
STRICT_MODEL = ALL_MODELS[0]
#: The most generous reading: every special terrain, embedded landings,
#: edge rows walkable.
LENIENT_MODEL = WalkModel(frozenset(OPTIONAL_TYPES), True, True)


def is_stair_event(event: int) -> bool:
    """Engine test at bank 5 $AE00: Event bit 6 -> Content is a screen index."""
    return bool(event & 0x40)


def exit_position_cell(exit_position: int) -> Tuple[int, int]:
    """ExitPosition -> (row, col). High nibble is the ROW (0-11), low nibble
    the column (0-15) — the same packing the edge-walk code masks with $F0
    for vertical moves."""
    return (min((exit_position >> 4) & 0x0F, ROWS - 1), exit_position & 0x0F)


# ---------------------------------------------------------------------------
# Port geometry
# ---------------------------------------------------------------------------

def exit_cells(direction: str) -> List[Tuple[int, int]]:
    """Cells the player must stand on to walk off the screen in ``direction``."""
    if direction == "right":
        return [(r, COLS - 1) for r in range(ROWS)]
    if direction == "left":
        return [(r, 0) for r in range(ROWS)]
    if direction == "down":
        return [(ROWS - 1, c) for c in range(COLS)]
    if direction == "up":
        return [(1, c) for c in range(COLS)]
    raise ValueError(direction)


def arrival_cells(side: str) -> List[Tuple[int, int]]:
    """Cells the player lands on when entering through the ``side`` edge
    (i.e. coming from the neighbour that lies on that side). Index-aligned
    with ``exit_cells(OPPOSITE[side])`` of the neighbour."""
    if side == "right":
        return [(r, COLS - 1) for r in range(ROWS)]
    if side == "left":
        return [(r, 0) for r in range(ROWS)]
    if side == "down":
        return [(ROWS - 2, c) for c in range(COLS)]
    if side == "up":
        return [(2, c) for c in range(COLS)]
    raise ValueError(side)


# ---------------------------------------------------------------------------
# Collision
# ---------------------------------------------------------------------------

@lru_cache(maxsize=4)
def _tile_type_table(
    attr_bytes: bytes, tile_bytes: bytes
) -> Tuple[Tuple[int, int, int, int], ...]:
    """Per map-tile: movement types of its (TL, TR, BL, BR) mini-tiles."""
    return tuple(
        tuple(attr_bytes[tile_bytes[tile * 4 + k]] >> 4 for k in range(4))
        for tile in range(256)
    )


def _type_table_for(rom_data: bytes) -> Tuple[Tuple[int, int, int, int], ...]:
    return _tile_type_table(
        bytes(rom_data[MINITILE_ATTR_TABLE: MINITILE_ATTR_TABLE + 256]),
        bytes(rom_data[TILE_TABLE: TILE_TABLE + 1024]),
    )


def collision_types(
    rom_data: bytes,
    top_tiles: int,
    bottom_tiles: int,
    datapointer: int,
) -> Tuple[int, ...]:
    """Movement type of each of the screen's 16 x 12 mini-tiles, row-major."""
    table = _type_table_for(rom_data)
    grid = build_tile_grid(rom_data, top_tiles, bottom_tiles, datapointer)
    out = [TYPE_SOLID] * _CELLS
    for r in range(6):
        row = grid[r]
        for c in range(8):
            tl, tr, bl, br = table[row[c]]
            base = (r * 2) * COLS + c * 2
            out[base] = tl
            out[base + 1] = tr
            out[base + COLS] = bl
            out[base + COLS + 1] = br
    return tuple(out)


@dataclass
class ScreenRegions:
    """Walkable regions of one screen under one model.

    ``region[cell]`` is the region id of the mini-tile at ``cell = row * 16 +
    col`` or -1 when it cannot be stood on.
    """

    types: Tuple[int, ...]
    region: List[int]
    count: int
    #: False when rows 1 and 11 only trigger the crossing (WalkModel.edge_rows)
    edge_rows: bool = True
    #: False when a jump does not join areas (WalkModel.jumps)
    jumps: bool = True

    def at(self, row: int, col: int) -> int:
        return self.region[row * COLS + col]

    def exit_at(self, direction: str, row: int, col: int) -> int:
        """Region that can walk off the screen in ``direction`` from the
        exit cell ``(row, col)``, or -1. Differs from :meth:`at` only when
        rows 1 and 11 cannot be stood on: then nobody leaves sideways from
        them."""
        if (
            not self.edge_rows
            and direction in ("left", "right")
            and row in (1, ROWS - 1)
        ):
            return -1
        return self.region[row * COLS + col]

    def stair_regions(self) -> Set[int]:
        return {
            self.region[i]
            for i, t in enumerate(self.types)
            if t in TYPE_STAIRS and self.region[i] >= 0
        }


#: Cell offsets that join two walkable cells into one region: a step to a
#: neighbour, or a jump. A jump carries the player exactly two cells in a
#: straight line and only the landing cell is tested, so a one-cell-thick
#: obstacle does not separate anything (confirmed on the running game).
_REACH: Tuple[Tuple[int, int], ...] = (
    (-1, 0), (1, 0), (0, -1), (0, 1),
    (-2, 0), (2, 0), (0, -2), (0, 2),
)


def _regions_from_types(
    types: Sequence[int],
    free: FrozenSet[int],
    edge_rows: bool = True,
    jumps: bool = True,
) -> ScreenRegions:
    region = [-1] * _CELLS
    count = 0
    # Row 0 is never entered by walking (see module docstring).
    top, bottom = (1, ROWS) if edge_rows else (2, ROWS - 1)
    reach = _REACH if jumps else _REACH[:4]
    for start in range(top * COLS, bottom * COLS):
        if region[start] != -1 or types[start] not in free:
            continue
        region[start] = count
        stack = [start]
        while stack:
            cell = stack.pop()
            r, c = divmod(cell, COLS)
            for dr, dc in reach:
                nr, nc = r + dr, c + dc
                if not (top <= nr < bottom and 0 <= nc < COLS):
                    continue
                n = nr * COLS + nc
                if region[n] == -1 and types[n] in free:
                    region[n] = count
                    stack.append(n)
        count += 1
    if not edge_rows:
        # Rows 1 and 11 are never stood on: stepping (or jumping) into one
        # crosses to the neighbour. A walkable cell there belongs to whoever
        # can step into it from the row inside, or jump into it from the
        # row behind that; otherwise it is a node of its own (a doorway
        # behind a shut door, say).
        for row, inner, behind in ((1, 2, 3), (ROWS - 1, ROWS - 2, ROWS - 3)):
            for c in range(COLS):
                cell = row * COLS + c
                if types[cell] not in free:
                    continue
                for src in ((inner, behind) if jumps else (inner,)):
                    rid = region[src * COLS + c]
                    if rid != -1:
                        region[cell] = rid
                        break
                else:
                    region[cell] = count
                    count += 1
    return ScreenRegions(
        types=tuple(types), region=region, count=count,
        edge_rows=edge_rows, jumps=jumps,
    )


def landing_regions(
    reg: ScreenRegions, row: int, col: int, embedded: bool
) -> Tuple[int, ...]:
    """Regions a player placed on ``(row, col)`` ends up in: the cell's own
    region when it is walkable; otherwise nothing — or, with ``embedded``
    landings, every walkable cell one step or one jump away."""
    rid = reg.at(row, col)
    if rid >= 0:
        return (rid,)
    if not embedded:
        return ()
    out: List[int] = []
    for dr, dc in (_REACH if reg.jumps else _REACH[:4]):
        r, c = row + dr, col + dc
        if 1 <= r < ROWS and 0 <= c < COLS:
            near = reg.at(r, c)
            if near >= 0 and near not in out:
                out.append(near)
    return tuple(out)


def screen_regions(
    rom_data: bytes,
    screen: WorldScreen,
    model: WalkModel = STRICT_MODEL,
) -> ScreenRegions:
    types = collision_types(
        rom_data, screen.top_tiles, screen.bottom_tiles, screen.datapointer
    )
    return _regions_from_types(
        types, model.free_types, model.edge_rows, model.jumps
    )


# ---------------------------------------------------------------------------
# Chapter walk graph
# ---------------------------------------------------------------------------

Node = Tuple[int, int]  # (screen index, region id)


@dataclass
class ChapterWalkGraph:
    """Directed graph over ``(screen, region)`` nodes for one chapter/model."""

    chapter_num: int
    model: WalkModel
    regions: Dict[int, ScreenRegions]
    #: Plain edge-walk edges only.
    walk_edges: Dict[Node, Set[Node]] = field(default_factory=dict)
    #: Stairway / warp edges (index-addressed transitions).
    jump_edges: Dict[Node, Set[Node]] = field(default_factory=dict)
    #: Nodes from which a building door ($FE edge) can be walked into.
    door_nodes: Set[Node] = field(default_factory=set)

    def nodes(self) -> List[Node]:
        return [
            (idx, rid)
            for idx, reg in sorted(self.regions.items())
            for rid in range(reg.count)
        ]

    def successors(self, node: Node, jumps: bool = True) -> Set[Node]:
        out = set(self.walk_edges.get(node, ()))
        if jumps:
            out |= self.jump_edges.get(node, set())
        return out

    def reachable_from(self, start: Iterable[Node], jumps: bool = True) -> Set[Node]:
        seen: Set[Node] = set()
        stack = [n for n in start]
        seen.update(stack)
        while stack:
            node = stack.pop()
            for nxt in self.successors(node, jumps):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        return seen

    def start_nodes(self, chapter: Chapter) -> List[Node]:
        """Where the player is dropped at chapter start / respawn."""
        root = CHAPTER_RESPAWN_SCREENS[chapter.chapter_num - 1]
        if not (0 <= root < chapter.screen_count):
            root = 0
        screen = chapter.get_screen(root)
        reg = self.regions[root]
        row, col = exit_position_cell(screen.exit_position)
        rid = reg.at(row, col)
        if rid >= 0:
            return [(root, rid)]
        # Spawn cell reads as blocked (door frame etc.) — fall back to every
        # region of the start screen rather than reporting an empty world.
        return [(root, r) for r in range(reg.count)]

    def strongly_connected(self, skip_screens: Optional[Set[int]] = None) -> Dict[Node, int]:
        """SCC id per node over the plain walk edges (Tarjan, iterative).

        Nodes on ``skip_screens`` take part in no edge, so each of them is
        its own component and never joins two areas together.
        """
        skip = skip_screens or set()
        index_of: Dict[Node, int] = {}
        low: Dict[Node, int] = {}
        on_stack: Set[Node] = set()
        stack: List[Node] = []
        comp: Dict[Node, int] = {}
        counter = 0
        comp_id = 0

        def succ(node: Node) -> List[Node]:
            if node[0] in skip:
                return []
            return [n for n in self.walk_edges.get(node, ()) if n[0] not in skip]

        for root in self.nodes():
            if root in index_of:
                continue
            work: List[Tuple[Node, int, List[Node]]] = [(root, 0, succ(root))]
            index_of[root] = low[root] = counter
            counter += 1
            stack.append(root)
            on_stack.add(root)
            while work:
                node, i, children = work[-1]
                if i < len(children):
                    work[-1] = (node, i + 1, children)
                    child = children[i]
                    if child not in index_of:
                        index_of[child] = low[child] = counter
                        counter += 1
                        stack.append(child)
                        on_stack.add(child)
                        work.append((child, 0, succ(child)))
                    elif child in on_stack:
                        low[node] = min(low[node], index_of[child])
                else:
                    work.pop()
                    if work:
                        parent = work[-1][0]
                        low[parent] = min(low[parent], low[node])
                    if low[node] == index_of[node]:
                        while True:
                            member = stack.pop()
                            on_stack.discard(member)
                            comp[member] = comp_id
                            if member == node:
                                break
                        comp_id += 1
        return comp


def _warp_row(chapter_num: int, rom_data: Optional[bytes]) -> List[int]:
    if not rom_data:
        return []
    off = WARP_DEST_TABLE + (chapter_num - 1) * WARP_DEST_SLOTS_PER_GROUP
    return list(rom_data[off: off + WARP_DEST_SLOTS_PER_GROUP])


def build_walk_graph(
    chapter: Chapter,
    rom_data: bytes,
    model: WalkModel = STRICT_MODEL,
    regions: Optional[Dict[int, ScreenRegions]] = None,
) -> ChapterWalkGraph:
    """Build the engine-true walk graph of ``chapter`` under ``model``.

    ``regions`` may be passed to reuse per-screen region maps (they depend
    only on a screen's own tiles, never on navigation).
    """
    total = chapter.screen_count
    if regions is None:
        regions = {
            s.relative_index: screen_regions(rom_data, s, model) for s in chapter
        }
    graph = ChapterWalkGraph(
        chapter_num=chapter.chapter_num, model=model, regions=regions
    )
    warp_row = _warp_row(chapter.chapter_num, rom_data)

    embedded = model.embedded

    def arrival_nodes(dest: int) -> List[Node]:
        if not (0 <= dest < total):
            return []
        d_screen = chapter.get_screen(dest)
        row, col = exit_position_cell(d_screen.exit_position)
        return [
            (dest, rid)
            for rid in landing_regions(regions[dest], row, col, embedded)
        ]

    for screen in chapter:
        idx = screen.relative_index
        reg = regions[idx]
        door_regions: Set[int] = set()

        for direction in DIRECTIONS:
            target = getattr(screen, f"screen_index_{direction}")
            if target == NAV_BLOCKED:
                continue
            exits = exit_cells(direction)
            if target == NAV_BUILDING_ENTRANCE:
                for (r, c) in exits:
                    rid = reg.exit_at(direction, r, c)
                    if rid >= 0:
                        door_regions.add(rid)
                continue
            if not (0 <= target < total):
                continue
            t_reg = regions[target]
            side = OPPOSITE[direction]
            arrivals = arrival_cells(side)
            # A player embedded on a left/right arrival cell is already on
            # that screen's exit line for the way back: pressing back walks
            # on to whatever lies behind the neighbour (normally the screen
            # just left, where it is a no-op).
            beyond = -1
            if embedded and direction in ("left", "right"):
                beyond = getattr(chapter.get_screen(target), f"screen_index_{side}")
                if beyond == idx or not (0 <= beyond < total):
                    beyond = -1
            beyond_cells = arrival_cells(direction)
            for i, ((r, c), (ar, ac)) in enumerate(zip(exits, arrivals)):
                rid = reg.exit_at(direction, r, c)
                if rid < 0:
                    continue
                for t_rid in landing_regions(t_reg, ar, ac, embedded):
                    graph.walk_edges.setdefault((idx, rid), set()).add((target, t_rid))
                if beyond >= 0 and t_reg.at(ar, ac) < 0:
                    br, bc = beyond_cells[i]
                    for b_rid in landing_regions(regions[beyond], br, bc, True):
                        graph.walk_edges.setdefault((idx, rid), set()).add((beyond, b_rid))

        for rid in door_regions:
            graph.door_nodes.add((idx, rid))

        # Stairways / ledge jumps: Event bit 6 -> Content is the destination,
        # arrival at the destination's ExitPosition.
        if is_stair_event(screen.event):
            dests = arrival_nodes(screen.content)
            if dests:
                sources = reg.stair_regions()
                if not sources:
                    # No trigger tile on the map (ledge jumps, script-driven
                    # transitions): any region of the screen can take it.
                    sources = set(range(reg.count))
                for rid in sources:
                    graph.jump_edges.setdefault((idx, rid), set()).update(dests)

        # Time doors / warps: a reachable $C0-$DF door opens the chapter's
        # whole $98C0 destination row.
        if warp_row and 0xC0 <= screen.content <= 0xDF and not is_stair_event(screen.event):
            sources = door_regions or set(range(reg.count))
            for dest_idx in warp_row:
                dests = arrival_nodes(dest_idx)
                for rid in sources:
                    if dests:
                        graph.jump_edges.setdefault((idx, rid), set()).update(dests)

    return graph
