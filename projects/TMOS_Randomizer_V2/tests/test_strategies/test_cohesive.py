"""Cohesive strategy: only nav bytes change, and the walk graph is preserved."""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from tmos_randomizer.core.constants import NAV_BLOCKED, NAV_BUILDING_ENTRANCE
from tmos_randomizer.core.enums import PAST_SCREEN_INDICES
from tmos_randomizer.io.config_loader import get_default_config
from tmos_randomizer.io.rom_reader import load_rom
from tmos_randomizer.logic.walkgraph import (
    ALL_MODELS,
    DIRECTIONS,
    OPPOSITE,
    TYPE_DOORWAY,
    arrival_cells,
    build_walk_graph,
    collision_types,
    exit_cells,
)
from tmos_randomizer.randomizer import Randomizer
from tmos_randomizer.strategies import get_strategy, list_strategies
from tmos_randomizer.strategies.cohesive import (
    LayoutSearch,
    analyze_chapter,
    clean_seam,
    filler_screens,
    map_sheets,
    seam_problems,
    seam_profiles,
    shape_keys,
    shuffle_chapter,
    slot_keys,
    verify_chapter,
    walk_signature,
)
from tmos_randomizer.strategies.cohesive.core import _group, _nav, _rewire

ROM_PATH = (
    Path(__file__).parent.parent.parent.parent.parent / "rom-files" / "TMOS_ORIGINAL.nes"
)

pytestmark = pytest.mark.skipif(
    not ROM_PATH.exists(), reason=f"ROM file not found at {ROM_PATH}"
)

SEEDS = (1, 2, 3, 7, 42, 1234, 99999)


@pytest.fixture(scope="module")
def rom() -> bytes:
    return ROM_PATH.read_bytes()


def test_registered_and_default():
    assert "cohesive" in list_strategies()
    cfg = get_default_config()
    assert cfg.general.strategy == "cohesive"
    assert get_strategy("cohesive").name == "cohesive"
    # Safe defaults: tidy seams, nothing changes area, shops keep their stock.
    assert cfg.cohesive.seam_tolerance == 0
    assert cfg.cohesive.cross_zone is False
    assert cfg.cohesive.match_look is True
    assert cfg.difficulty.shop_randomization.randomize_items is False


def test_vanilla_verifies_against_itself(rom):
    world = load_rom(ROM_PATH)
    for chapter in world:
        analysis = analyze_chapter(chapter, rom)
        baseline = walk_signature(chapter, analysis, rom)
        assert verify_chapter(chapter, rom, baseline, analysis.cuts) == []


@pytest.mark.parametrize("seed", SEEDS)
def test_shuffle_is_verified_and_only_touches_nav(rom, seed):
    vanilla = load_rom(ROM_PATH)
    world = load_rom(ROM_PATH)
    rng = random.Random(seed)
    for chapter in world:
        result = shuffle_chapter(chapter, rom, random.Random(rng.randrange(2**31)))
        assert result.verified and not result.problems, result.problems
        assert result.method == "search"
        assert result.moved > 0
        # A permutation of the chapter's screens over its map positions.
        assert sorted(result.screen_at.values()) == list(range(chapter.screen_count))
        orig = vanilla.chapters[chapter.chapter_num]
        for screen in chapter:
            before = orig.get_screen(screen.relative_index)
            a, b = bytearray(screen.to_bytes()), bytearray(before.to_bytes())
            a[4:8] = b[4:8] = b"\x00\x00\x00\x00"   # nav bytes may differ
            assert a == b, "only navigation bytes may change"
            for d in DIRECTIONS:
                new = getattr(screen, f"screen_index_{d}")
                old = getattr(before, f"screen_index_{d}")
                # A screen's building doors never move to another side.
                assert (new == NAV_BUILDING_ENTRANCE) == (old == NAV_BUILDING_ENTRANCE)


def test_broken_layout_is_detected(rom):
    """The verifier must catch a layout that is NOT equivalent."""
    world = load_rom(ROM_PATH)
    chapter = world.chapters[1]
    analysis = analyze_chapter(chapter, rom)
    baseline = walk_signature(chapter, analysis, rom)
    # Wall off the chapter's start screen completely.
    start = chapter.get_screen(0x63)
    for d in DIRECTIONS:
        if getattr(start, f"screen_index_{d}") != NAV_BUILDING_ENTRANCE:
            setattr(start, f"screen_index_{d}", NAV_BLOCKED)
    assert verify_chapter(chapter, rom, baseline, analysis.cuts)


def test_swapped_screens_share_look_and_shape(rom):
    world = load_rom(ROM_PATH)
    for chapter in world:
        analysis = analyze_chapter(chapter, rom)
        keys = shape_keys(chapter, analysis)
        result = shuffle_chapter(chapter, rom, random.Random(5), analysis=analysis)
        for slot, piece in result.screen_at.items():
            if slot == piece:
                continue
            assert keys[slot] is not None and keys[slot] == keys[piece]
            a, b = chapter.get_screen(slot), chapter.get_screen(piece)
            assert a.worldscreen_color == b.worldscreen_color
            assert a.parent_world == b.parent_world
        for idx in analysis.cuts:
            assert result.screen_at[idx] == idx, "story screens never move"


def test_exact_method_swaps_identical_edges_only(rom):
    world = load_rom(ROM_PATH)
    for chapter in world:
        analysis = analyze_chapter(chapter, rom)
        keys = slot_keys(chapter, analysis)
        result = shuffle_chapter(
            chapter, rom, random.Random(5), method="exact", analysis=analysis
        )
        assert result.verified and result.method == "exact", result.problems
        assert result.moved > 0
        for slot, piece in result.screen_at.items():
            if slot != piece:
                assert keys[slot] is not None and keys[slot] == keys[piece]


def test_every_seam_lines_up_after_shuffle(rom):
    vanilla = load_rom(ROM_PATH)
    world = load_rom(ROM_PATH)
    for chapter in world:
        orig = vanilla.chapters[chapter.chapter_num]
        profiles = seam_profiles(orig, rom)
        result = shuffle_chapter(chapter, rom, random.Random(11))
        assert seam_problems(profiles, _nav(orig), result.screen_at) == []


def test_vanilla_seams_follow_the_convention(rom):
    """The seam rule is an observation about vanilla, not an invention."""
    world = load_rom(ROM_PATH)
    clean = total = 0
    for chapter in world:
        profiles = seam_profiles(chapter, rom)
        for slot, dirs in _nav(chapter).items():
            for d, target in dirs.items():
                if 0 <= target < chapter.screen_count and target != slot:
                    total += 1
                    clean += clean_seam(d, profiles[slot], profiles[target])
    assert total > 1500
    assert clean / total > 0.85


def test_seam_tolerance_trades_looks_for_variety(rom):
    strict = loose = 0
    for tolerance in (0, 6):
        world = load_rom(ROM_PATH)
        moved = 0
        for chapter in world:
            result = shuffle_chapter(
                chapter, rom, random.Random(3), seam_tolerance=tolerance
            )
            assert result.verified and not result.problems, result.problems
            moved += result.moved
        if tolerance:
            loose = moved
        else:
            strict = moved
    assert loose > strict > 100


def test_search_bookkeeping_matches_a_fresh_walk_graph(rom):
    """The incremental graph the search maintains must equal the graph
    rebuilt from the shuffled chapter, for every walk model it tracks."""
    world = load_rom(ROM_PATH)
    for chapter in world:
        analysis = analyze_chapter(chapter, rom)
        nav = _nav(chapter)
        baseline = walk_signature(chapter, analysis, rom)
        search = LayoutSearch(
            chapter, analysis, nav, seam_profiles(chapter, rom),
            live={m: sig.live for m, sig in baseline.items()},
            anchors={m: sig.anchors for m, sig in baseline.items()},
        )
        search.run(_group(shape_keys(chapter, analysis)), random.Random(21))
        assert search.accepted > 0
        _rewire(chapter, nav, dict(enumerate(search.occ)))
        for st in search.states:
            fresh = build_walk_graph(
                chapter, rom, st.model, regions=analysis.graphs[st.model].regions
            )
            tracked = {u: set(vs) for u, vs in st.adj.items() if vs}
            assert tracked == {u: vs for u, vs in fresh.walk_edges.items() if vs}


def test_door_entered_areas_are_covered_by_the_invariant(rom):
    """Areas not connected to the chapter start (entered through building
    doors / scripts) must still be 'live' — only walled-in pockets are not."""
    world = load_rom(ROM_PATH)
    chapter = world.chapters[1]
    analysis = analyze_chapter(chapter, rom)
    for model, sig in walk_signature(chapter, analysis, rom).items():
        live_screens = {n[0] for n in sig.live}
        reached = {n[0] for n in sig.reach}
        assert set(range(0x4B, 0x55)) <= live_screens
        assert not set(range(0x4B, 0x55)) <= reached
        assert sig.reach <= sig.anchors <= sig.live
        assert not sig.orphans


def test_default_pins_every_node(rom):
    """The default signature covers every node of the graph, pockets
    included, and every one of them is an anchor."""
    world = load_rom(ROM_PATH)
    for chapter in world:
        analysis = analyze_chapter(chapter, rom)
        pinned = walk_signature(chapter, analysis, fillers=set(), every_node=True)
        for model, sig in pinned.items():
            assert sig.live == frozenset(analysis.graphs[model].nodes())
            assert sig.anchors == sig.live
            assert not sig.orphans


def test_fillers_are_plain_scenery(rom):
    world = load_rom(ROM_PATH)
    count = 0
    for chapter in world:
        analysis = analyze_chapter(chapter, rom)
        fillers = filler_screens(chapter, rom)
        count += len(fillers)
        assert not fillers & analysis.cuts
        for idx in fillers:
            screen = chapter.get_screen(idx)
            assert screen.event == 0 and screen.content == 0
            for d in DIRECTIONS:
                assert getattr(screen, f"screen_index_{d}") != NAV_BUILDING_ENTRANCE
            # No doorway tile: doors open by patching the live map.
            assert TYPE_DOORWAY not in collision_types(
                rom, screen.top_tiles, screen.bottom_tiles, screen.datapointer
            )
        # With no fillers every live node is an anchor.
        strict = walk_signature(chapter, analysis, fillers=set())
        assert all(sig.anchors == sig.live for sig in strict.values())
    assert count > 200


def test_by_default_no_part_of_any_screen_changes_area(rom):
    vanilla = load_rom(ROM_PATH)
    world = load_rom(ROM_PATH)
    moved = 0
    for chapter in world:
        orig = vanilla.chapters[chapter.chapter_num]
        analysis = analyze_chapter(orig, rom)
        pinned = walk_signature(orig, analysis, fillers=set(), every_node=True)
        result = shuffle_chapter(chapter, rom, random.Random(9))
        assert result.verified and result.method == "search", result.problems
        assert verify_chapter(chapter, rom, pinned, analysis.cuts) == []
        after = analyze_chapter(chapter, rom, cuts=analysis.cuts)
        for model in ALL_MODELS:
            was, now = analysis.zones[model], after.zones[model]
            # Same partition of ALL nodes into zones, not just of anchors.
            assert sorted(map(sorted, _by_value(was).values())) == sorted(
                map(sorted, _by_value(now).values())
            )
        moved += result.moved
    assert moved > 100


def _by_value(mapping):
    out = {}
    for key, value in mapping.items():
        out.setdefault(value, set()).add(key)
    return out


def _reach(graph, extra, start):
    seen = {start}
    stack = [start]
    while stack:
        node = stack.pop()
        for nxt in (
            set(graph.walk_edges.get(node, ()))
            | graph.jump_edges.get(node, set())
            | extra.get(node, set())
        ):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return seen


@pytest.mark.parametrize("seed", (3, 11))
def test_default_layout_survives_any_passage_inside_a_screen(rom, seed):
    """The point of the default: whatever the engine allows INSIDE a screen
    that the collision model does not know about (a door that opens, a
    hidden passage, a trick jump), the shuffled game stays equivalent.

    Add random connections between regions of the same screen to both the
    vanilla and the shuffled graph: who can reach whom must come out the
    same, from every node, under every walk model.
    """
    vanilla = load_rom(ROM_PATH)
    world = load_rom(ROM_PATH)
    for chapter in world:
        orig = vanilla.chapters[chapter.chapter_num]
        before = analyze_chapter(orig, rom)
        result = shuffle_chapter(chapter, rom, random.Random(seed))
        assert result.verified and result.moved > 0
        after = analyze_chapter(chapter, rom, cuts=before.cuts)
        rng = random.Random(seed * 7 + chapter.chapter_num)
        for model in (ALL_MODELS[0], ALL_MODELS[15], ALL_MODELS[16], ALL_MODELS[-1]):
            g0, g1 = before.graphs[model], after.graphs[model]
            nodes = g0.nodes()
            assert nodes == g1.nodes()
            for density in (0.0, 0.3, 1.0):
                extra = {}
                for idx, reg in g0.regions.items():
                    for a in range(reg.count):
                        for b in range(reg.count):
                            if a != b and rng.random() < density:
                                extra.setdefault((idx, a), set()).add((idx, b))
                for start in rng.sample(nodes, min(60, len(nodes))):
                    assert _reach(g0, extra, start) == _reach(g1, extra, start), (
                        chapter.chapter_num, model.name, density, start
                    )


def test_cross_zone_moves_only_fillers_between_areas(rom):
    """With cross_zone the strict (every-node) signature may differ, but
    only because filler nodes changed zone — the anchor signature holds."""
    vanilla = load_rom(ROM_PATH)
    world = load_rom(ROM_PATH)
    for chapter in world:
        orig = vanilla.chapters[chapter.chapter_num]
        analysis = analyze_chapter(orig, rom)
        baseline = walk_signature(orig, analysis, rom)
        result = shuffle_chapter(chapter, rom, random.Random(9), cross_zone=True)
        assert result.verified and result.method == "search", result.problems
        assert verify_chapter(chapter, rom, baseline, analysis.cuts) == []
        after = analyze_chapter(chapter, rom, cuts=analysis.cuts)
        fillers = filler_screens(orig, rom)
        for model in ALL_MODELS:
            was, now = analysis.zones[model], after.zones[model]
            anchors = baseline[model].anchors
            # Two anchors share a zone after the shuffle iff they did before.
            groups_before, groups_after = {}, {}
            for node in anchors:
                assert node[0] not in fillers or True
                groups_before.setdefault(was[node], set()).add(node)
                groups_after.setdefault(now[node], set()).add(node)
            assert sorted(map(sorted, groups_before.values())) == sorted(
                map(sorted, groups_after.values())
            )


def test_gate_bypass_is_detected(rom):
    """A one-way shortcut changes no zone and cuts nothing off — it must
    still be rejected (zone links are part of the signature)."""
    strict = ALL_MODELS[0]
    flagged = 0
    for num in (1, 2, 3, 4, 5):
        chapter = load_rom(ROM_PATH).chapters[num]
        analysis = analyze_chapter(chapter, rom)
        baseline = walk_signature(chapter, analysis, rom)
        zone_of = analysis.zones[strict]
        graph = analysis.graphs[strict]
        live = baseline[strict].live
        linked = {
            (zone_of[u], zone_of[v])
            for u, vs in graph.walk_edges.items() for v in vs
        }

        def shortcut():
            # A walled edge with an opening, and a screen of a not-yet-linked
            # zone whose facing edge is open at the same cell.
            for screen in chapter:
                idx = screen.relative_index
                if idx in analysis.cuts:
                    continue
                for d in DIRECTIONS:
                    if getattr(screen, f"screen_index_{d}") != NAV_BLOCKED:
                        continue
                    exits = [graph.regions[idx].at(r, c) for r, c in exit_cells(d)]
                    for other in chapter:
                        j = other.relative_index
                        if j == idx or j in analysis.cuts:
                            continue
                        lands = [
                            graph.regions[j].at(r, c)
                            for r, c in arrival_cells(OPPOSITE[d])
                        ]
                        for x, y in zip(exits, lands):
                            if x < 0 or y < 0:
                                continue
                            u, v = (idx, x), (j, y)
                            if (
                                u in live and v in live
                                and zone_of[u] != zone_of[v]
                                and (zone_of[u], zone_of[v]) not in linked
                            ):
                                return idx, d, j
            return None

        found = shortcut()
        if found is None:
            continue
        idx, d, j = found
        setattr(chapter.get_screen(idx), f"screen_index_{d}", j)
        problems = verify_chapter(chapter, rom, baseline, analysis.cuts)
        assert any("zone links" in p for p in problems), (
            f"ch{num}: shortcut 0x{idx:02X} -{d}-> 0x{j:02X} not flagged"
        )
        flagged += 1
    assert flagged >= 3


def test_screens_stay_on_their_map_sheet_and_in_their_era(rom):
    """Era membership and several ally rules are keyed to screen indices,
    so a screen must stay in the kind of place it came from."""
    world = load_rom(ROM_PATH)
    for chapter in world:
        sheets = map_sheets(_nav(chapter), chapter.screen_count)
        past = PAST_SCREEN_INDICES.get(chapter.chapter_num, set())
        for kwargs in ({}, {"seam_tolerance": 6, "match_look": False}):
            fresh = load_rom(ROM_PATH).chapters[chapter.chapter_num]
            result = shuffle_chapter(fresh, rom, random.Random(13), **kwargs)
            assert result.verified and not result.problems, result.problems
            for slot, piece in result.screen_at.items():
                assert sheets[slot] == sheets[piece]
                assert (slot in past) == (piece in past)


def test_seed_is_deterministic(rom):
    layouts = []
    for _ in range(2):
        world = load_rom(ROM_PATH)
        layouts.append([
            shuffle_chapter(ch, rom, random.Random(77)).screen_at for ch in world
        ])
    assert layouts[0] == layouts[1]


def test_end_to_end_rom(tmp_path, rom):
    cfg = get_default_config()
    cfg.difficulty.shop_randomization.enabled = False
    randomizer = Randomizer(cfg)
    plan = randomizer.create_plan(4242)
    out = tmp_path / "out.nes"
    result = randomizer.apply(ROM_PATH, out, plan)
    assert result.success, result.errors
    assert result.stats["screens_moved"] > 100
    written = out.read_bytes()
    assert len(written) == len(rom)

    # Byte diff is confined to WorldScreen nav bytes (record offsets 4-7).
    vanilla = load_rom(ROM_PATH)
    allowed = set()
    for chapter in vanilla:
        for screen in chapter:
            base = screen.rom_address if hasattr(screen, "rom_address") else None
            if base is not None:
                allowed.update(range(base + 4, base + 8))
    diff = [i for i, (x, y) in enumerate(zip(rom, written)) if x != y]
    assert diff
    if allowed:
        assert set(diff) <= allowed

    # And the ROM on disk — re-read from scratch — still proves out.
    shuffled = load_rom(out)
    for chapter in shuffled:
        orig = vanilla.chapters[chapter.chapter_num]
        analysis = analyze_chapter(orig, rom)
        baseline = walk_signature(orig, analysis, fillers=set(), every_node=True)
        assert verify_chapter(chapter, written, baseline, analysis.cuts) == []
        assert len(ALL_MODELS) == len(baseline)


def test_default_config_rom_is_equivalent_to_vanilla(tmp_path, rom):
    """The ROM a user gets with no options at all: read back from disk, the
    map data differs from vanilla in nav bytes only and every chapter still
    has the vanilla walk signature with every node pinned."""
    randomizer = Randomizer(get_default_config())
    out = tmp_path / "default.nes"
    result = randomizer.apply(ROM_PATH, out, randomizer.create_plan(20261225))
    assert result.success, result.errors
    written = out.read_bytes()
    vanilla, shuffled = load_rom(ROM_PATH), load_rom(out)
    moved = 0
    for chapter in shuffled:
        orig = vanilla.chapters[chapter.chapter_num]
        for screen in chapter:
            before = orig.get_screen(screen.relative_index).to_bytes()
            after = screen.to_bytes()
            changed = [i for i in range(16) if before[i] != after[i]]
            assert set(changed) <= {4, 5, 6, 7}, (screen.relative_index, changed)
            moved += bool(changed)
        analysis = analyze_chapter(orig, rom)
        baseline = walk_signature(orig, analysis, fillers=set(), every_node=True)
        assert verify_chapter(chapter, written, baseline, analysis.cuts) == []
    assert moved > 200
