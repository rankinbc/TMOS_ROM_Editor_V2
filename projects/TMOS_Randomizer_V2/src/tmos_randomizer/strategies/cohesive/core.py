"""Cohesive shuffle — the algorithm.

Goal: a randomized world that is *cohesive* (every screen looks exactly as
the designers drew it and every connection lines up) and *finishable* (any
way of completing the original game still works).

What is randomized: which screen sits at which map position. Nothing else
in the ROM changes — tiles, objects, Content, Event, palettes, stairway
targets, warp table and respawn table are untouched, and every screen keeps
its index, so every index-keyed engine table keeps working. Only nav bytes
(WorldScreen bytes 4-7) are rewritten.

How it stays finishable — the *zone invariant*:

1. Build the engine-true walk graph (``logic.walkgraph``) of the vanilla
   chapter under every terrain model. Nodes are ``(screen, region)``.
2. A **zone** is a set of nodes mutually reachable by plain walking — no
   locked door, hidden passage, stairway, time door, one-way drop or story
   screen in between. Story / scripted screens ("cuts") are never moved and
   never part of a zone.
3. Screens with anything on them — a building door, a stairway (either
   end), a warp target, the respawn point, any Event/Content byte — are
   **anchors**. Plain scenery screens are **filler**.
4. A shuffled layout is accepted only if, under every walk model,

   * the anchors are grouped into zones exactly as in vanilla,
   * the zone -> zone links are exactly the vanilla links,
   * every filler region is part of one of those zones (nothing dangles,
     nothing is sealed off), and no walled-in pocket has been opened.

   So every gate still separates the same two areas, every door, NPC, item,
   boss and stairway is still in the area it started in, and no shortcut
   exists that vanilla does not have. Anything reachable in vanilla with a
   given set of items is reachable in the shuffle with the same set. A
   filler screen may end up in a different area than it started in — that
   changes the scenery of the area, not what it connects to.

How it stays cohesive: every connection must satisfy the seam rule in
``seams`` (openings meet openings, walls meet walls), and screens only
trade places with screens of the same connection shape and look.

Two generators feed the verifier:

* ``search`` (default) — ``search.LayoutSearch`` swaps screens pair by pair
  and keeps a swap when both rules hold.
* ``exact`` — screens trade places only with screens whose edges are
  identical cell for cell (``slot_keys``). Fewer screens move; kept as the
  fallback and as a simpler-to-reason-about mode.

``verify_chapter`` re-derives everything from the shuffled data instead of
trusting either generator.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

from ...core.chapter import Chapter
from ...core.constants import (
    CHAPTER_RESPAWN_SCREENS,
    NAV_BLOCKED,
    NAV_BUILDING_ENTRANCE,
    WARP_DEST_SLOTS_PER_GROUP,
    WARP_DEST_TABLE,
)
from ...core.enums import PAST_SCREEN_INDICES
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
    TYPE_DOORWAY,
    collision_types,
    exit_cells,
    exit_position_cell,
    landing_regions,
)
from .search import LayoutSearch
from .seams import seam_problems, seam_profiles

__all__ = [
    "ChapterShuffle",
    "ChapterAnalysis",
    "analyze_chapter",
    "cut_screens",
    "slot_keys",
    "shape_keys",
    "map_sheets",
    "shuffle_chapter",
    "verify_chapter",
    "walk_signature",
    "live_nodes",
    "filler_screens",
    "anchor_nodes",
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
    cache: Dict[Tuple[Tuple[int, ...], FrozenSet[int], bool, bool], ScreenRegions] = {}
    out: Dict[WalkModel, Dict[int, ScreenRegions]] = {m: {} for m in ALL_MODELS}
    for screen in chapter:
        types = collision_types(
            rom_data, screen.top_tiles, screen.bottom_tiles, screen.datapointer
        )
        present = frozenset(types)
        for model in ALL_MODELS:
            key = (types, model.extra & present, model.edge_rows, model.jumps)
            reg = cache.get(key)
            if reg is None:
                reg = _regions_from_types(
                    types, model.free_types, model.edge_rows, model.jumps
                )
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
    past = PAST_SCREEN_INDICES.get(chapter.chapter_num, set())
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
            idx in past,       # era is keyed to the screen index by the engine
        )
    return keys


def shape_keys(
    chapter: Chapter,
    analysis: ChapterAnalysis,
    *,
    match_look: bool = True,
) -> Dict[int, Optional[tuple]]:
    """Candidate key for the layout search: where the building doors are,
    the look, and the contiguous map (:func:`map_sheets`) the screen is on.
    Two screens with the same shape key *may* trade places;
    whether a given trade is kept is decided by the seam rule and the zone
    invariant.

    Unlike :func:`slot_keys` this does not tell a side with a neighbour from
    a side with nothing beyond it — ``seams.wall_ok`` decides that case by
    case. The same screens are pinned (``None``) as in :func:`slot_keys`.
    """
    exact = slot_keys(chapter, analysis, match_look=match_look)
    sheet = map_sheets(_nav(chapter), chapter.screen_count)
    out: Dict[int, Optional[tuple]] = {}
    for idx, key in exact.items():
        if key is None:
            out[idx] = None
            continue
        sides = tuple("open" if k in ("nav", "wall") else k for k in key[0])
        out[idx] = (sides, key[3], key[4], sheet[idx])
    return out


def map_sheets(nav: Dict[int, Dict[str, int]], total: int) -> Dict[int, int]:
    """Contiguous maps of a chapter: screens joined, in either direction, by
    nav pointers. The present-day overworld, the past, each town, palace
    and cave are separate sheets, linked only by stairways, time doors and
    building doors.

    A screen never leaves its sheet. Several engine rules are keyed to
    screen *indices* (which screens belong to the past, where allies may
    not follow, ...), so a screen has to stay in the kind of place those
    rules were written for.
    """
    parent = list(range(total))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, dirs in nav.items():
        for target in dirs.values():
            if 0 <= target < total:
                ra, rb = find(a), find(target)
                if ra != rb:
                    parent[max(ra, rb)] = min(ra, rb)
    return {idx: find(idx) for idx in range(total)}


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
    #: generator that produced the accepted layout: search / exact / vanilla
    method: str = "vanilla"
    proposals: int = 0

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


def _group(keys: Dict[int, Optional[tuple]]) -> List[List[int]]:
    """Slots grouped by key (deterministic order), groups of 2+ only."""
    groups: Dict[tuple, List[int]] = {}
    for idx in sorted(keys):
        key = keys[idx]
        if key is not None:
            groups.setdefault(key, []).append(idx)
    return [g for g in sorted(groups.values(), key=lambda g: g[0]) if len(g) > 1]


def _exact_layout(
    groups: List[List[int]], total: int, rng: random.Random, intensity: float
) -> Dict[int, int]:
    layout = {idx: idx for idx in range(total)}
    for slots in groups:
        if intensity < 1.0 and rng.random() >= intensity:
            continue
        for slot, piece in zip(slots, _sattolo(slots, rng)):
            layout[slot] = piece
    return layout


def shuffle_chapter(
    chapter: Chapter,
    rom_data: bytes,
    rng: random.Random,
    *,
    match_look: bool = True,
    intensity: float = 1.0,
    method: str = "search",
    seam_tolerance: int = 0,
    cross_zone: bool = False,
    analysis: Optional[ChapterAnalysis] = None,
) -> ChapterShuffle:
    """Shuffle ``chapter`` in place (nav bytes only) and verify the result.

    ``method`` is ``"search"`` (pair-swap search, most variety) or
    ``"exact"`` (identical-edge groups only). ``intensity`` (0-1) is the
    share of candidates that get shuffled. ``seam_tolerance`` is how many
    cells of a new seam may break the seam rule (0 = as tidy as vanilla;
    higher trades looks for variety, never finishability). ``cross_zone``
    False (default) pins every region of every screen to its area, which
    keeps the proof valid whatever happens *inside* a screen (jumps, doors
    that open, hidden passages); True lets plain scenery screens move
    between areas and relies on the collision model seeing every passage
    inside those screens (see module docstring).

    A layout that fails verification is discarded; the next generator is
    tried and, failing all, the chapter is left exactly as it was
    (``verified`` False). ``problems`` lists why any attempt was rejected.
    """
    if method not in ("search", "exact"):
        raise ValueError(f"unknown cohesive method {method!r}")
    total = chapter.screen_count
    analysis = analysis or analyze_chapter(chapter, rom_data)
    nav_before = _nav(chapter)
    baseline = walk_signature(
        chapter, analysis, rom_data,
        fillers=None if cross_zone else set(),
        every_node=not cross_zone,
    )
    profiles = seam_profiles(chapter, rom_data)
    identity = {idx: idx for idx in range(total)}

    result = ChapterShuffle(chapter_num=chapter.chapter_num, screen_at=dict(identity))
    exact_groups = _group(slot_keys(chapter, analysis, match_look=match_look))

    def search_layout() -> Dict[int, int]:
        groups = _group(shape_keys(chapter, analysis, match_look=match_look))
        result.groups = len(groups)
        result.movable = sum(len(g) for g in groups)
        search = LayoutSearch(
            chapter, analysis, nav_before, profiles,
            live={model: sig.live for model, sig in baseline.items()},
            anchors={model: sig.anchors for model, sig in baseline.items()},
            seam_tolerance=seam_tolerance,
            cross_zone=cross_zone,
        )
        search.run(groups, rng, intensity=intensity)
        result.proposals = search.proposals
        return dict(enumerate(search.occ))

    def exact_layout() -> Dict[int, int]:
        result.groups = len(exact_groups)
        result.movable = sum(len(g) for g in exact_groups)
        return _exact_layout(exact_groups, total, rng, intensity)

    generators = [("exact", exact_layout)]
    if method == "search":
        generators.insert(0, ("search", search_layout))

    for name, generate in generators:
        layout = generate()
        _rewire(chapter, nav_before, layout)
        problems = verify_chapter(chapter, rom_data, baseline, analysis.cuts)
        problems += seam_problems(profiles, nav_before, layout, seam_tolerance)
        if not problems:
            result.screen_at = layout
            result.moved = sum(1 for s, p in layout.items() if s != p)
            result.method = name
            result.verified = True
            return result
        result.problems += [f"[{name}] {p}" for p in problems]

    # Never ship an unproven layout: put the chapter back. Vanilla is the
    # baseline, so this is finishable by definition — re-check anyway so a
    # botched restore can never slip through.
    _rewire(chapter, nav_before, identity)
    result.method = "vanilla"
    result.verified = not verify_chapter(chapter, rom_data, baseline, analysis.cuts)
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

def live_nodes(
    chapter: Chapter,
    graph: ChapterWalkGraph,
    zone_of: Dict[Node, int],
    cuts: Set[int],
) -> FrozenSet[Node]:
    """Every node that can matter to the game — all of them except *dead
    pockets*: a walled-in region nothing leads into (no walk edge, no
    stairway or warp, not where the screen's own entry position is) that
    is not part of any larger area and not on a story screen.

    Deliberately NOT "reachable from the chapter start": palaces, dungeons
    and other areas entered through building doors or scripts are not
    connected to the start in the walk graph, and they matter.
    """
    entered: Set[Node] = set()
    for u, targets in graph.walk_edges.items():
        entered.update(v for v in targets if v != u)
    for targets in graph.jump_edges.values():
        entered.update(targets)
    entered.update(graph.start_nodes(chapter))

    zone_size: Dict[int, int] = {}
    for zone in zone_of.values():
        zone_size[zone] = zone_size.get(zone, 0) + 1

    live: Set[Node] = set()
    for screen in chapter:
        idx = screen.relative_index
        reg = graph.regions[idx]
        row, col = exit_position_cell(screen.exit_position)
        entry = set(landing_regions(reg, row, col, True))
        for rid in range(reg.count):
            node = (idx, rid)
            if (
                idx in cuts
                or node in entered
                or rid in entry
                or zone_size[zone_of[node]] > 1
            ):
                live.add(node)
    return frozenset(live)


def filler_screens(chapter: Chapter, rom_data: bytes) -> Set[int]:
    """Plain scenery: screens with no Event, no Content, no building door
    and no doorway tile, that no stairway or warp leads to and that are not
    the respawn point. Which area such a screen belongs to carries no
    meaning for the game.

    Doorway tiles (type $C) rule a screen out because the engine opens
    doors by patching the live map: the frame under a doorway reads as
    solid in ROM and becomes a passage at run time."""
    total = chapter.screen_count
    targets: Set[int] = set()
    for screen in chapter:
        if screen.event & 0x40:                       # stairway destination
            targets.add(screen.content)
    off = WARP_DEST_TABLE + (chapter.chapter_num - 1) * WARP_DEST_SLOTS_PER_GROUP
    targets.update(rom_data[off: off + WARP_DEST_SLOTS_PER_GROUP])
    targets.add(CHAPTER_RESPAWN_SCREENS[chapter.chapter_num - 1])
    targets.add(0)                                    # start_nodes() fallback
    out: Set[int] = set()
    for screen in chapter:
        idx = screen.relative_index
        if screen.event != 0x00 or screen.content != 0x00 or idx in targets:
            continue
        nav = [getattr(screen, f"screen_index_{d}") for d in DIRECTIONS]
        if NAV_BUILDING_ENTRANCE in nav:
            continue
        if any(not (0 <= t < total) and t != NAV_BLOCKED for t in nav):
            continue                                  # odd pointer: leave alone
        types = collision_types(
            rom_data, screen.top_tiles, screen.bottom_tiles, screen.datapointer
        )
        if TYPE_DOORWAY in types:
            continue
        out.add(idx)
    return out


def anchor_nodes(
    zone_of: Dict[Node, int],
    live: FrozenSet[Node],
    fillers: Set[int],
) -> FrozenSet[Node]:
    """Live nodes whose zone membership must not change: everything on a
    non-filler screen, plus every node of a zone that would otherwise have
    no anchor at all (so that each live zone is identified by its anchors)."""
    anchors = {node for node in live if node[0] not in fillers}
    anchored_zones = {zone_of[node] for node in anchors}
    anchors.update(node for node in live if zone_of[node] not in anchored_zones)
    return frozenset(anchors)


@dataclass(frozen=True)
class Signature:
    """What must not change under one walk model."""

    live: FrozenSet[Node]                    # nodes the invariant covers
    anchors: FrozenSet[Node]                 # nodes that must keep their zone
    reach: FrozenSet[Node]                   # anchors reachable from the start
    zones: FrozenSet[FrozenSet[Node]]        # anchors grouped by zone
    links: FrozenSet[Tuple[Node, Node]]      # zone -> zone links (by anchor)
    doors: FrozenSet[Node]                   # live building doors
    orphans: FrozenSet[Node]                 # live nodes in no anchored zone


def walk_signature(
    chapter: Chapter,
    analysis: ChapterAnalysis,
    rom_data: Optional[bytes] = None,
    *,
    like: Optional[Dict[WalkModel, Signature]] = None,
    fillers: Optional[Set[int]] = None,
    every_node: bool = False,
) -> Dict[WalkModel, Signature]:
    """Per walk model: how the anchors are grouped into zones, the links
    between zones, the anchors reachable from the chapter start and the
    usable building doors.

    For the vanilla chapter pass ``rom_data`` (to tell filler from anchors)
    or an explicit ``fillers`` set — an empty set makes every screen an
    anchor, i.e. no screen may change zone at all; ``every_node`` also
    counts walled-in pockets as live. Together they pin every node of the
    graph, and then the comparison stays valid for ANY extra connections
    inside a screen that the collision model does not know about. For a
    shuffled chapter pass ``like`` = the vanilla signature: which nodes are
    live and which are anchors is a property of the screens themselves and
    is taken from there.
    """
    if like is None and fillers is None:
        if rom_data is None:
            raise ValueError("walk_signature needs rom_data, fillers or like")
        fillers = filler_screens(chapter, rom_data)
    sig: Dict[WalkModel, Signature] = {}
    for model in ALL_MODELS:
        graph = analysis.graphs[model]
        zone_of = analysis.zones[model]
        if like is not None:
            live, anchors = like[model].live, like[model].anchors
        else:
            live = (
                frozenset(graph.nodes()) if every_node
                else live_nodes(chapter, graph, zone_of, analysis.cuts)
            )
            anchors = anchor_nodes(zone_of, live, fillers)

        by_zone: Dict[int, List[Node]] = {}
        for node in anchors:
            by_zone.setdefault(zone_of[node], []).append(node)
        name = {zone: min(nodes) for zone, nodes in by_zone.items()}
        orphans = frozenset(n for n in live if zone_of[n] not in name)

        links = set()
        for u in live:
            zu = zone_of[u]
            src = name.get(zu, u)
            for v in graph.walk_edges.get(u, ()):
                if v not in live:               # a walled-in pocket was opened
                    links.add((src, v))
                elif zone_of[v] != zu:
                    links.add((src, name.get(zone_of[v], v)))

        reach = graph.reachable_from(graph.start_nodes(chapter))
        sig[model] = Signature(
            live=live,
            anchors=anchors,
            reach=frozenset(reach & anchors),
            zones=frozenset(frozenset(v) for v in by_zone.values()),
            links=frozenset(links),
            doors=frozenset(graph.door_nodes & live),
            orphans=orphans,
        )
    return sig


def verify_chapter(
    chapter: Chapter,
    rom_data: bytes,
    baseline: Dict[WalkModel, Signature],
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
    current = walk_signature(chapter, after, like=baseline)
    ch = chapter.chapter_num
    for model in ALL_MODELS:
        was, now = baseline[model], current[model]
        if now.reach != was.reach:
            lost = sorted({n[0] for n in was.reach - now.reach})
            gained = sorted({n[0] for n in now.reach - was.reach})
            problems.append(
                f"ch{ch} [{model.name}] reachability changed: "
                f"lost {[f'0x{i:02X}' for i in lost[:8]]} "
                f"gained {[f'0x{i:02X}' for i in gained[:8]]}"
            )
        if now.zones != was.zones:
            problems.append(
                f"ch{ch} [{model.name}] zone structure changed "
                f"({len(was.zones)} -> {len(now.zones)} zones)"
            )
        if now.links != was.links:
            problems.append(
                f"ch{ch} [{model.name}] zone links changed "
                f"(+{len(now.links - was.links)} / -{len(was.links - now.links)})"
            )
        if now.doors != was.doors:
            problems.append(f"ch{ch} [{model.name}] usable doors changed")
        if now.orphans != was.orphans:
            stray = sorted({n[0] for n in now.orphans - was.orphans})
            problems.append(
                f"ch{ch} [{model.name}] screens left outside every area: "
                f"{[f'0x{i:02X}' for i in stray[:8]]}"
            )
    return problems
