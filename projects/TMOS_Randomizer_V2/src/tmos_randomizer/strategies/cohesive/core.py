"""Cohesive shuffle — the algorithm.

Goal: a randomized world that is *cohesive* (every screen looks exactly as
the designers drew it and every connection lines up) and *finishable* (any
way of completing the original game still works).

Method — screens trade places only with screens they are provably
interchangeable with:

1. Build the engine-true walk graph (``logic.walkgraph``) of the vanilla
   chapter under every terrain model.
2. Give every screen a **slot key**:

   * which directions lead to a neighbour / a building door / a wall,
   * the exact walkable pattern of every connected edge (exit line and
     arrival line, at 16px resolution, under every terrain model),
   * how those edge openings are joined inside the screen,
   * which **zone** each opening belongs to. A zone is a set of screen
     regions that are mutually reachable by plain walking — no locked door,
     hidden passage, stairway, time door, one-way drop or story screen in
     between.
   * its look (palette + area) so a swap never mixes biomes.

3. Shuffle screens among slots with the same key and re-point the
   neighbours' nav bytes. Nothing else in the ROM changes: tiles, objects,
   Content, Event, palettes, stairway targets, warp table and respawn table
   are untouched, and every screen keeps its index, so every index-keyed
   engine table keeps working.

Why it is finishable: identical edge patterns + identical internal joins
mean the walk graph of the shuffled world is the vanilla walk graph with
screens relabelled *inside their own zone*. Every gate still separates the
same two zones and every door, NPC, item, boss and stairway is still in the
zone it started in — so anything reachable in vanilla with a given set of
items is reachable in the shuffle with the same set.

``verify_chapter`` re-derives all of this from the shuffled data instead of
trusting the construction.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

from ...core.chapter import Chapter
from ...core.constants import NAV_BLOCKED, NAV_BUILDING_ENTRANCE
from ...logic.walkgraph import (
    ALL_MODELS,
    DIRECTIONS,
    OPPOSITE,
    ChapterWalkGraph,
    ScreenRegions,
    WalkModel,
    _regions_from_types,
    arrival_cells,
    build_walk_graph,
    collision_types,
    exit_cells,
)

__all__ = [
    "ChapterShuffle",
    "ChapterAnalysis",
    "analyze_chapter",
    "cut_screens",
    "slot_keys",
    "shuffle_chapter",
    "verify_chapter",
    "walk_signature",
]

Node = Tuple[int, int]

# Event bytes that are plain scenery as far as traversal goes: nothing,
# the two documented-safe values, and a bare stairway.
_PLAIN_EVENTS = frozenset({0x00, 0x08, 0x22, 0x40})
# Boss phases + victory screen: chapter-keyed scripts, never moved.
_STORY_CONTENT = frozenset(range(0x21, 0x2C))


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------

@dataclass
class ChapterAnalysis:
    """Walk graphs + zones of one chapter under every terrain model."""

    chapter_num: int
    graphs: Dict[WalkModel, ChapterWalkGraph]
    zones: Dict[WalkModel, Dict[Node, int]]
    cuts: Set[int]


def cut_screens(chapter: Chapter) -> Set[int]:
    """Screens that may hide a gate the tile data cannot show (story events,
    scripted NPCs, boss approaches). They are never moved, and no zone is
    allowed to extend through them."""
    out: Set[int] = set()
    for screen in chapter:
        if screen.event not in _PLAIN_EVENTS or screen.content in _STORY_CONTENT:
            out.add(screen.relative_index)
    return out


def _all_regions(
    chapter: Chapter,
    rom_data: bytes,
) -> Dict[WalkModel, Dict[int, ScreenRegions]]:
    """Per-model region maps, sharing work between models that agree on a
    screen (most screens contain no special terrain at all)."""
    cache: Dict[Tuple[Tuple[int, ...], FrozenSet[int]], ScreenRegions] = {}
    out: Dict[WalkModel, Dict[int, ScreenRegions]] = {m: {} for m in ALL_MODELS}
    for screen in chapter:
        types = collision_types(
            rom_data, screen.top_tiles, screen.bottom_tiles, screen.datapointer
        )
        present = frozenset(types)
        for model in ALL_MODELS:
            key = (types, model.extra & present)
            reg = cache.get(key)
            if reg is None:
                reg = _regions_from_types(types, model.free_types)
                cache[key] = reg
            out[model][screen.relative_index] = reg
    return out


def analyze_chapter(
    chapter: Chapter,
    rom_data: bytes,
    cuts: Optional[Set[int]] = None,
) -> ChapterAnalysis:
    cuts = cut_screens(chapter) if cuts is None else cuts
    regions = _all_regions(chapter, rom_data)
    graphs: Dict[WalkModel, ChapterWalkGraph] = {}
    zones: Dict[WalkModel, Dict[Node, int]] = {}
    for model in ALL_MODELS:
        graph = build_walk_graph(chapter, rom_data, model, regions=regions[model])
        graphs[model] = graph
        zones[model] = graph.strongly_connected(skip_screens=cuts)
    return ChapterAnalysis(
        chapter_num=chapter.chapter_num, graphs=graphs, zones=zones, cuts=cuts
    )


# ---------------------------------------------------------------------------
# Slot keys
# ---------------------------------------------------------------------------

def _nav(chapter: Chapter) -> Dict[int, Dict[str, int]]:
    return {
        s.relative_index: {
            d: getattr(s, f"screen_index_{d}") for d in DIRECTIONS
        }
        for s in chapter
    }


def _in_sides(nav: Dict[int, Dict[str, int]], total: int) -> Dict[int, Set[str]]:
    """Sides through which some screen walks INTO each screen."""
    out: Dict[int, Set[str]] = {idx: set() for idx in nav}
    for dirs in nav.values():
        for d, tgt in dirs.items():
            if 0 <= tgt < total and tgt in out:
                out[tgt].add(OPPOSITE[d])
    return out


def slot_keys(
    chapter: Chapter,
    analysis: ChapterAnalysis,
    *,
    match_look: bool = True,
) -> Dict[int, Optional[tuple]]:
    """Interchangeability key per screen, or ``None`` when the screen must
    stay where it is."""
    total = chapter.screen_count
    nav = _nav(chapter)
    in_sides = _in_sides(nav, total)
    keys: Dict[int, Optional[tuple]] = {}

    for screen in chapter:
        idx = screen.relative_index
        if idx in analysis.cuts:
            keys[idx] = None
            continue

        kinds: List[object] = []
        out_dirs: List[str] = []
        for d in DIRECTIONS:
            tgt = nav[idx][d]
            if tgt == NAV_BLOCKED:
                kinds.append("wall")
            elif tgt == NAV_BUILDING_ENTRANCE:
                kinds.append("door")
            elif 0 <= tgt < total:
                kinds.append("self" if tgt == idx else "nav")
                out_dirs.append(d)
            else:
                kinds.append(("raw", tgt))  # out-of-range pointer: keep as-is
        sides_in = [d for d in DIRECTIONS if d in in_sides[idx]]
        if not out_dirs and not sides_in:
            keys[idx] = None  # no walk connection at all — nothing to shuffle
            continue

        lines: List[List[Tuple[int, int]]] = (
            [exit_cells(d) for d in out_dirs]
            + [arrival_cells(side) for side in sides_in]
        )

        per_model: List[tuple] = []
        any_open = False
        for model in ALL_MODELS:
            reg = analysis.graphs[model].regions[idx]
            zone_of = analysis.zones[model]
            canon: Dict[int, int] = {}
            pattern: List[int] = []
            for line in lines:
                for (r, c) in line:
                    rid = reg.at(r, c)
                    if rid < 0:
                        pattern.append(-1)
                    else:
                        pattern.append(canon.setdefault(rid, len(canon)))
            if canon:
                any_open = True
            zone_ids = tuple(
                zone_of[(idx, rid)]
                for rid, _ in sorted(canon.items(), key=lambda kv: kv[1])
            )
            per_model.append((tuple(pattern), zone_ids))
        if not any_open:
            keys[idx] = None  # connected on paper, sealed in practice
            continue

        look: tuple = ()
        if match_look:
            look = (screen.parent_world, screen.worldscreen_color)
        keys[idx] = (
            tuple(kinds),
            tuple(sides_in),
            tuple(per_model),
            look,
        )
    return keys


# ---------------------------------------------------------------------------
# Shuffle
# ---------------------------------------------------------------------------

@dataclass
class ChapterShuffle:
    """Outcome of shuffling one chapter."""

    chapter_num: int
    #: slot (vanilla screen index whose map position this is) -> screen now there
    screen_at: Dict[int, int] = field(default_factory=dict)
    movable: int = 0
    moved: int = 0
    groups: int = 0
    verified: bool = False
    problems: List[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.screen_at)


def _sattolo(items: Sequence[int], rng: random.Random) -> List[int]:
    """Random cyclic permutation — every element lands somewhere new."""
    out = list(items)
    for i in range(len(out) - 1, 0, -1):
        j = rng.randrange(i)
        out[i], out[j] = out[j], out[i]
    return out


def shuffle_chapter(
    chapter: Chapter,
    rom_data: bytes,
    rng: random.Random,
    *,
    match_look: bool = True,
    intensity: float = 1.0,
    analysis: Optional[ChapterAnalysis] = None,
) -> ChapterShuffle:
    """Shuffle ``chapter`` in place (nav bytes only) and verify the result.

    ``intensity`` (0-1) is the share of interchangeable groups that get
    shuffled. On a failed verification the chapter is restored to vanilla.
    """
    total = chapter.screen_count
    analysis = analysis or analyze_chapter(chapter, rom_data)
    keys = slot_keys(chapter, analysis, match_look=match_look)
    nav_before = _nav(chapter)
    baseline = walk_signature(chapter, analysis)

    groups: Dict[tuple, List[int]] = {}
    for idx in sorted(keys):
        key = keys[idx]
        if key is not None:
            groups.setdefault(key, []).append(idx)

    result = ChapterShuffle(chapter_num=chapter.chapter_num)
    result.screen_at = {idx: idx for idx in range(total)}
    for key in sorted(groups, key=lambda k: groups[k][0]):
        slots = groups[key]
        if len(slots) < 2:
            continue
        result.movable += len(slots)
        result.groups += 1
        if intensity < 1.0 and rng.random() >= intensity:
            continue
        for slot, piece in zip(slots, _sattolo(slots, rng)):
            result.screen_at[slot] = piece

    _rewire(chapter, nav_before, result.screen_at)
    result.moved = sum(1 for s, p in result.screen_at.items() if s != p)

    result.problems = verify_chapter(chapter, rom_data, baseline, analysis.cuts)
    result.verified = not result.problems
    if not result.verified:
        # Never ship an unproven layout: put the chapter back.
        _rewire(chapter, nav_before, {idx: idx for idx in range(total)})
        result.screen_at = {idx: idx for idx in range(total)}
        result.moved = 0
    return result


def _rewire(
    chapter: Chapter,
    nav_before: Dict[int, Dict[str, int]],
    screen_at: Dict[int, int],
) -> None:
    """Point every screen's nav bytes at whoever now occupies the
    neighbouring slots. Door ($FE) / wall ($FF) bytes belong to the slot and
    are identical for every screen allowed into it."""
    total = chapter.screen_count
    for slot, piece in screen_at.items():
        screen = chapter.get_screen(piece)
        changed = False
        for d in DIRECTIONS:
            old = nav_before[slot][d]
            new = screen_at[old] if 0 <= old < total else old
            attr = f"screen_index_{d}"
            if getattr(screen, attr) != new:
                setattr(screen, attr, new)
                changed = True
        if changed:
            screen.mark_modified()


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------

def walk_signature(
    chapter: Chapter,
    analysis: ChapterAnalysis,
) -> Dict[WalkModel, Tuple[FrozenSet[Node], FrozenSet[FrozenSet[Node]], FrozenSet[Node]]]:
    """What must not change: per terrain model, (everything reachable from
    the chapter start, the zone partition, the set of reachable doors)."""
    sig = {}
    for model in ALL_MODELS:
        graph = analysis.graphs[model]
        reach = frozenset(graph.reachable_from(graph.start_nodes(chapter)))
        by_zone: Dict[int, Set[Node]] = {}
        for node, zone in analysis.zones[model].items():
            by_zone.setdefault(zone, set()).add(node)
        partition = frozenset(frozenset(v) for v in by_zone.values())
        doors = frozenset(graph.door_nodes & reach)
        sig[model] = (reach, partition, doors)
    return sig


def verify_chapter(
    chapter: Chapter,
    rom_data: bytes,
    baseline: Dict[WalkModel, tuple],
    cuts: Set[int],
) -> List[str]:
    """Rebuild the walk graph of the (shuffled) chapter from scratch and
    compare it with the vanilla signature. Returns human-readable problems;
    empty means proven equivalent.

    Region ids depend only on a screen's own tiles, and screens keep their
    indices, so ``(screen, region)`` nodes are directly comparable.
    """
    problems: List[str] = []
    after = analyze_chapter(chapter, rom_data, cuts=cuts)
    current = walk_signature(chapter, after)
    ch = chapter.chapter_num
    for model in ALL_MODELS:
        reach0, zones0, doors0 = baseline[model]
        reach1, zones1, doors1 = current[model]
        if reach1 != reach0:
            lost = sorted({n[0] for n in reach0 - reach1})
            gained = sorted({n[0] for n in reach1 - reach0})
            problems.append(
                f"ch{ch} [{model.name}] reachability changed: "
                f"lost {[f'0x{i:02X}' for i in lost[:8]]} "
                f"gained {[f'0x{i:02X}' for i in gained[:8]]}"
            )
        if zones1 != zones0:
            problems.append(
                f"ch{ch} [{model.name}] zone structure changed "
                f"({len(zones0)} -> {len(zones1)} zones)"
            )
        if doors1 != doors0:
            problems.append(f"ch{ch} [{model.name}] reachable doors changed")
    return problems
