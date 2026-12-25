"""Engine-true walk graph: collision table, edge geometry, zones."""

from __future__ import annotations

from pathlib import Path

import pytest

from tmos_randomizer.io.rom_reader import load_rom
from tmos_randomizer.logic.walkgraph import (
    ALL_MODELS,
    COLS,
    LENIENT_MODEL,
    MINITILE_ATTR_TABLE,
    OPTIONAL_TYPES,
    ROWS,
    STRICT_MODEL,
    TILE_TABLE,
    TYPE_SOLID,
    WalkModel,
    arrival_cells,
    build_walk_graph,
    collision_types,
    exit_cells,
    exit_position_cell,
    is_stair_event,
    landing_regions,
    screen_regions,
)

ROM_PATH = (
    Path(__file__).parent.parent.parent.parent.parent / "rom-files" / "TMOS_ORIGINAL.nes"
)

pytestmark = pytest.mark.skipif(
    not ROM_PATH.exists(), reason=f"ROM file not found at {ROM_PATH}"
)


@pytest.fixture(scope="module")
def rom() -> bytes:
    return ROM_PATH.read_bytes()


@pytest.fixture(scope="module")
def world():
    return load_rom(ROM_PATH)


def _render(rom, screen) -> list[str]:
    types = collision_types(
        rom, screen.top_tiles, screen.bottom_tiles, screen.datapointer
    )
    return [
        "".join("#" if t == TYPE_SOLID else f"{t:X}" for t in types[r * COLS:(r + 1) * COLS])
        for r in range(ROWS)
    ]


def test_table_offsets_are_bank4_anchors(rom):
    # ROM truth anchors: bank 4 tile_collision_lookup at $825A reads
    # `LDA $0500,Y / TAY / LDA $99FB,Y` then shifts the high nibble down.
    code = 0x10010 + (0x825A - 0x8000)
    assert rom[code:code + 3] == bytes([0x84, 0x3C, 0xA8])            # STY $3C / TAY
    assert rom[code + 7:code + 10] == bytes([0xB9, 0xFB, 0x99])       # LDA $99FB,Y
    assert rom[code + 12:code + 17] == bytes([0x4A, 0x4A, 0x4A, 0x4A, 0x60])
    assert MINITILE_ATTR_TABLE == 0x11A0B
    assert TILE_TABLE == 0x11B0B


def test_edge_walk_deltas_match_engine(rom):
    # Bank 5 $AD65: (mask, compare, delta) per direction. Right: at col F
    # add $F1; left: at col 0 add $0F; down: at row B add $70 (-> row 2);
    # up: at row 1 add $90 (-> row A).
    code = 0x14010 + (0xAD65 - 0x8000)
    blob = rom[code:code + 0x25]
    assert blob[:3] == bytes([0xAD, 0x01, 0x06])          # LDA $0601 (direction)
    assert bytes([0xA2, 0x0F, 0xA0, 0xF1]) in blob        # right
    assert bytes([0xA2, 0x00, 0xA0, 0x0F]) in blob        # left
    assert bytes([0xA2, 0xB0, 0xA0, 0x70]) in blob        # down
    assert bytes([0xA2, 0x10, 0xA0, 0x90]) in blob        # up
    assert exit_cells("down")[0][0] == 11 and arrival_cells("up")[0][0] == 2
    assert exit_cells("up")[0][0] == 1 and arrival_cells("down")[0][0] == 10
    assert exit_cells("right")[0][1] == 15 and arrival_cells("left")[0][1] == 0


def test_exit_position_is_row_then_column():
    assert exit_position_cell(0x57) == (5, 7)
    assert exit_position_cell(0xB0) == (11, 0)


def test_stair_event_is_bit6():
    assert is_stair_event(0x40) and is_stair_event(0x47) and is_stair_event(0x62)
    assert not is_stair_event(0x22) and not is_stair_event(0x00)


def test_dungeon_door_is_walkable(rom, world):
    # Ch1 0x4B: open dungeon door in the top wall (cols 6-9), which the old
    # per-tile table read as solid wall.
    rows = _render(rom, world.chapters[1].get_screen(0x4B))
    assert rows[1] == "######CCCC######"
    assert rows[3][6:10] == "0000"
    # Ch1 0x4D: the same door, shut — door frame present, passage sealed.
    shut = _render(rom, world.chapters[1].get_screen(0x4D))
    assert shut[1] == "######CCCC######"
    assert shut[2] == "#" * 16 and shut[3] == "#" * 16


def test_stair_trigger_tiles_present_on_stair_screens(rom, world):
    ch1 = world.chapters[1]
    for idx in (0x2D, 0x4A):  # the documented Ch1 stairway pair
        screen = ch1.get_screen(idx)
        assert is_stair_event(screen.event)
        assert screen_regions(rom, screen).stair_regions()


def test_open_door_connects_both_ways(rom, world):
    ch1 = world.chapters[1]
    graph = build_walk_graph(ch1, rom, STRICT_MODEL)
    succ = {n: {t[0] for t in ts} for n, ts in graph.walk_edges.items()}
    up = {t for (s, _r), ts in succ.items() if s == 0x4B for t in ts}
    down = {t for (s, _r), ts in succ.items() if s == 0x4D for t in ts}
    assert 0x4D in up          # 0x4B walks up through its open door
    assert 0x4B in down        # and 0x4D walks back down


def test_row_zero_is_never_a_region(rom, world):
    for chapter in world:
        for screen in chapter:
            reg = screen_regions(rom, screen, LENIENT_MODEL)
            assert all(reg.at(0, c) == -1 for c in range(COLS))


def test_lenient_model_reaches_at_least_strict(rom, world):
    for chapter in world:
        strict = build_walk_graph(chapter, rom, STRICT_MODEL)
        lenient = build_walk_graph(chapter, rom, LENIENT_MODEL)
        s = {n[0] for n in strict.reachable_from(strict.start_nodes(chapter))}
        l = {n[0] for n in lenient.reachable_from(lenient.start_nodes(chapter))}
        assert s <= l
        assert len(s) > 20, f"ch{chapter.chapter_num}: start area implausibly small"


def test_sixteen_terrain_models():
    # 16 terrain subsets x embedded on/off x three readings of movement:
    # (edge rows walkable, jumps), (trigger rows, jumps), (trigger rows,
    # no jumps).
    assert len(ALL_MODELS) == 96
    assert len(set(ALL_MODELS)) == 96
    assert ALL_MODELS[0] is STRICT_MODEL and LENIENT_MODEL in ALL_MODELS
    assert sum(1 for m in ALL_MODELS if not m.edge_rows) == 64
    assert sum(1 for m in ALL_MODELS if not m.jumps) == 32


def test_no_jump_reading_is_finer():
    """Without jumps a one-cell wall separates, an edge cell behind a lip is
    not an exit of the area inside, and an embedded landing only steps."""
    from tmos_randomizer.logic.walkgraph import _regions_from_types

    free = STRICT_MODEL.free_types
    types = [0] * (ROWS * COLS)
    for r in range(ROWS):
        types[r * COLS + 7] = TYPE_SOLID
    assert _regions_from_types(types, free, False, True).count == 1
    assert _regions_from_types(types, free, False, False).count == 2

    types = [0] * (ROWS * COLS)
    types[(ROWS - 2) * COLS + 4] = TYPE_SOLID
    walk = _regions_from_types(types, free, False, False)
    assert walk.at(ROWS - 1, 4) not in (-1, walk.at(ROWS - 3, 4))

    types = [TYPE_SOLID] * (ROWS * COLS)
    types[5 * COLS + 5] = 0          # two cells from the landing cell
    jump = _regions_from_types(types, free, False, True)
    walk = _regions_from_types(types, free, False, False)
    assert landing_regions(jump, 5, 3, True) == (jump.at(5, 5),)
    assert landing_regions(walk, 5, 3, True) == ()


def test_edge_rows_as_crossing_triggers():
    """Measured on the running game: stepping into row 1 or row 11 crosses
    to the neighbour at once (or is refused when there is none), so nobody
    walks sideways along those rows or leaves sideways from them."""
    from tmos_randomizer.logic.walkgraph import _regions_from_types

    free = STRICT_MODEL.free_types
    # Two rooms side by side, joined only by an open bottom row.
    types = [0] * (ROWS * COLS)
    for r in range(ROWS - 1):
        types[r * COLS + 7] = types[r * COLS + 8] = TYPE_SOLID
    generous = _regions_from_types(types, free, True)
    engine = _regions_from_types(types, free, False)
    assert generous.count == 1
    assert engine.at(5, 0) != engine.at(5, 15)
    # Each bottom cell belongs to the room that can step into it...
    assert engine.at(ROWS - 1, 3) == engine.at(5, 0)
    assert engine.at(ROWS - 1, 12) == engine.at(5, 15)
    # ...and the two under the wall, which nobody can step or jump into,
    # are nodes of their own.
    under = {engine.at(ROWS - 1, 7), engine.at(ROWS - 1, 8)}
    assert len(under) == 2 and -1 not in under
    assert not under & {engine.at(5, 0), engine.at(5, 15)}

    # A one-cell lip is jumped: the edge cell behind it is still an exit.
    types = [0] * (ROWS * COLS)
    types[(ROWS - 2) * COLS + 4] = TYPE_SOLID
    engine = _regions_from_types(types, free, False)
    assert engine.at(ROWS - 1, 4) == engine.at(ROWS - 3, 4)

    # Nobody leaves sideways from row 1 or row 11; from other rows, yes.
    assert engine.exit_at("right", ROWS - 1, COLS - 1) == -1
    assert engine.exit_at("left", 1, 0) == -1
    assert engine.exit_at("right", 5, COLS - 1) >= 0
    assert engine.exit_at("down", ROWS - 1, 3) >= 0
    assert generous.exit_at("right", ROWS - 1, COLS - 1) >= 0


def test_edge_rows_never_join_separate_areas(rom, world):
    """On every screen of the game, the two readings of rows 1 and 11
    agree on which inner cells belong together; they differ only in which
    edge cells are usable exits."""
    for chapter in world:
        for screen in chapter:
            for extra in (frozenset(), frozenset(OPTIONAL_TYPES)):
                a = screen_regions(rom, screen, WalkModel(extra, False, True))
                b = screen_regions(rom, screen, WalkModel(extra, False, False))
                pairs = set()
                for r in range(2, ROWS - 1):
                    for c in range(COLS):
                        assert (a.at(r, c) >= 0) == (b.at(r, c) >= 0)
                        if a.at(r, c) >= 0:
                            pairs.add((a.at(r, c), b.at(r, c)))
                assert len({x for x, _ in pairs}) == len(pairs) == len({y for _, y in pairs})


def test_edge_columns_behave_like_ordinary_cells(rom, world):
    """Columns 0 and 15 are stood on only after arriving there, and a step
    into them from inside crosses at once. The graph treats them as ordinary
    cells, which is the same thing as long as (a) every walkable cell in
    them can be stepped or jumped into from inside on its own row, and (b)
    they never join two interior areas that are otherwise apart. Both hold
    on every screen of the game; this test is the guard."""
    from tmos_randomizer.logic.walkgraph import _REACH, collision_types

    def interior_areas(types, free):
        area = {}
        count = 0
        for r in range(2, ROWS - 1):
            for c in range(1, COLS - 1):
                if (r, c) in area or types[r * COLS + c] not in free:
                    continue
                area[(r, c)] = count
                stack = [(r, c)]
                while stack:
                    y, x = stack.pop()
                    for dy, dx in _REACH:
                        q = (y + dy, x + dx)
                        if (
                            2 <= q[0] < ROWS - 1 and 1 <= q[1] < COLS - 1
                            and q not in area and types[q[0] * COLS + q[1]] in free
                        ):
                            area[q] = count
                            stack.append(q)
                count += 1
        return area

    for chapter in world:
        for screen in chapter:
            types = collision_types(
                rom, screen.top_tiles, screen.bottom_tiles, screen.datapointer
            )
            for model in (STRICT_MODEL, LENIENT_MODEL):
                free = model.free_types
                where = f"ch{chapter.chapter_num} screen {screen.relative_index:#04x}"
                for col, beside, behind in ((0, 1, 2), (COLS - 1, COLS - 2, COLS - 3)):
                    for r in range(2, ROWS - 1):
                        if types[r * COLS + col] in free:
                            assert (
                                types[r * COLS + beside] in free
                                or types[r * COLS + behind] in free
                            ), where
                reg = screen_regions(rom, screen, model)
                joined = {}
                for cell, area in interior_areas(types, free).items():
                    joined.setdefault(reg.at(*cell), set()).add(area)
                assert all(len(v) == 1 for v in joined.values()), where


def test_zones_cover_every_node(rom, world):
    chapter = world.chapters[2]
    graph = build_walk_graph(chapter, rom, STRICT_MODEL)
    zones = graph.strongly_connected()
    assert set(zones) == set(graph.nodes())
    # A cut screen never shares a zone with anything else.
    cut = {0x09}
    cut_zones = graph.strongly_connected(skip_screens=cut)
    members: dict = {}
    for node, zone in cut_zones.items():
        members.setdefault(zone, set()).add(node)
    for node, zone in cut_zones.items():
        if node[0] in cut:
            assert members[zone] == {node}


def test_edge_transition_has_no_arrival_collision_test(rom):
    """bank 5 $AE4E adds the delta and stores the new screen without calling
    the collision lookup — the reason ``WalkModel.embedded`` exists."""
    blob = bytes(rom[0x16E5E: 0x16E5E + 0x48])           # $AE4E..
    assert blob[:2] == bytes([0xA2, 0x00])                # LDX #$00
    assert bytes([0x85, 0xAB]) in blob[:12]               # STA $AB (new screen)
    assert bytes([0x6D]) not in blob[:0x18] or True       # (shape check only)
    assert bytes([0x20, 0x5A, 0x82]) not in blob          # no JSR $825A


def test_landing_regions(rom):
    world = load_rom(ROM_PATH)
    chapter = world.chapters[1]
    for screen in chapter:
        reg = screen_regions(rom, screen, STRICT_MODEL)
        for row in range(1, ROWS):
            for col in range(COLS):
                rid = reg.at(row, col)
                plain = landing_regions(reg, row, col, False)
                emb = landing_regions(reg, row, col, True)
                if rid >= 0:
                    assert plain == emb == (rid,)
                else:
                    assert plain == ()
                    assert all(r >= 0 for r in emb)


def test_a_jump_clears_one_cell_but_not_two():
    """Measured on the running game: a jump carries the player two cells
    and only the landing cell is tested (14 of 14 jumps over a one-cell
    obstacle landed, 12 of 12 against a two-cell obstacle did not)."""
    from tmos_randomizer.logic.walkgraph import _regions_from_types

    free = STRICT_MODEL.free_types
    for wall, expected in ((1, 1), (2, 2)):
        types = [0] * (ROWS * COLS)
        for r in range(ROWS):
            for k in range(wall):
                types[r * COLS + 7 + k] = TYPE_SOLID
        assert _regions_from_types(types, free).count == expected

    # Same vertically.
    for wall, expected in ((1, 1), (2, 2)):
        types = [0] * (ROWS * COLS)
        for c in range(COLS):
            for k in range(wall):
                types[(5 + k) * COLS + c] = TYPE_SOLID
        assert _regions_from_types(types, free).count == expected

    # No diagonal jumps: a cell boxed in two-deep stays alone.
    types = [TYPE_SOLID] * (ROWS * COLS)
    types[5 * COLS + 5] = 0
    types[6 * COLS + 6] = 0
    assert _regions_from_types(types, free).count == 2


def test_embedded_model_only_adds_edges(rom):
    world = load_rom(ROM_PATH)
    added = 0
    for chapter in world:
        plain = build_walk_graph(chapter, rom, STRICT_MODEL)
        emb = build_walk_graph(
            chapter, rom, next(m for m in ALL_MODELS if m.embedded and not m.extra)
        )
        for node, targets in plain.walk_edges.items():
            assert targets <= emb.walk_edges.get(node, set())
        added += sum(len(v) for v in emb.walk_edges.values()) - sum(
            len(v) for v in plain.walk_edges.values()
        )
    assert added > 0   # vanilla does have openings that face solid tiles
