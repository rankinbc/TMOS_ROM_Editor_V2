"""Cohesive strategy: only nav bytes change, and the walk graph is preserved."""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from tmos_randomizer.core.constants import NAV_BLOCKED, NAV_BUILDING_ENTRANCE
from tmos_randomizer.io.config_loader import get_default_config
from tmos_randomizer.io.rom_reader import load_rom
from tmos_randomizer.logic.walkgraph import ALL_MODELS, DIRECTIONS
from tmos_randomizer.randomizer import Randomizer
from tmos_randomizer.strategies import get_strategy, list_strategies
from tmos_randomizer.strategies.cohesive import (
    analyze_chapter,
    shuffle_chapter,
    slot_keys,
    verify_chapter,
    walk_signature,
)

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
    assert get_default_config().general.strategy == "cohesive"
    assert get_strategy("cohesive").name == "cohesive"


def test_vanilla_verifies_against_itself(rom):
    world = load_rom(ROM_PATH)
    for chapter in world:
        analysis = analyze_chapter(chapter, rom)
        baseline = walk_signature(chapter, analysis)
        assert verify_chapter(chapter, rom, baseline, analysis.cuts) == []


@pytest.mark.parametrize("seed", SEEDS)
def test_shuffle_is_verified_and_only_touches_nav(rom, seed):
    vanilla = load_rom(ROM_PATH)
    world = load_rom(ROM_PATH)
    rng = random.Random(seed)
    for chapter in world:
        result = shuffle_chapter(chapter, rom, random.Random(rng.randrange(2**31)))
        assert result.verified, result.problems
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
                # Doors and walls stay doors and walls.
                assert (new == NAV_BUILDING_ENTRANCE) == (old == NAV_BUILDING_ENTRANCE)
                assert (new == NAV_BLOCKED) == (old == NAV_BLOCKED)


def test_broken_layout_is_detected(rom):
    """The verifier must catch a layout that is NOT equivalent."""
    world = load_rom(ROM_PATH)
    chapter = world.chapters[1]
    analysis = analyze_chapter(chapter, rom)
    baseline = walk_signature(chapter, analysis)
    # Wall off the chapter's start screen completely.
    start = chapter.get_screen(0x63)
    for d in DIRECTIONS:
        if getattr(start, f"screen_index_{d}") != NAV_BUILDING_ENTRANCE:
            setattr(start, f"screen_index_{d}", NAV_BLOCKED)
    assert verify_chapter(chapter, rom, baseline, analysis.cuts)


def test_swapped_screens_share_look_and_key(rom):
    world = load_rom(ROM_PATH)
    for chapter in world:
        analysis = analyze_chapter(chapter, rom)
        keys = slot_keys(chapter, analysis)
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
        baseline = walk_signature(orig, analysis)
        assert verify_chapter(chapter, written, baseline, analysis.cuts) == []
        assert len(ALL_MODELS) == len(baseline)
