"""Layout search — move screens a few at a time, keeping two invariants.

A *slot* is a map position (named after the vanilla screen that sits
there); the slot graph — which slot lies in which direction, where the
walls and building doors are — never changes. The search only changes which
screen occupies which slot, and keeps a move when:

1. **Seams line up** (``seams.seam_ok``) on every connection that touches
   the moved slots, and
2. **the zone invariant holds**, under every walk model:

   * every live *zone* (set of screen regions mutually reachable by plain
     walking, story screens excluded) is still strongly connected, and
   * the set of zone -> zone links is exactly the vanilla one — no link
     lost (nothing cut off), none gained (no gate bypassed, no dead pocket
     opened).

   Screens keep their index and their tiles, so ``(screen, region)`` nodes
   and their zone labels stay meaningful while screens move. Both
   conditions are checked incrementally (only the handful of connections a
   move touches change), which is what makes thousands of trial moves per
   second possible.

   With ``cross_zone`` a moved *filler* region (plain scenery, see
   ``core.filler_screens``) may join another zone: it takes the label of a
   zone it is directly connected to in both directions. Anchor regions
   never change label, so the zones keep their identity.

Moves: pair swaps, three-way rotations, and *block* swaps (a screen and as
many of its neighbours as it takes trade places with a matching group
elsewhere, carrying their internal seams along — the only way to move
screens whose seam with a neighbour is unique).

The caller re-verifies the final layout from scratch (``core.verify_chapter``)
— this module is the fast path, not the proof.
"""

from __future__ import annotations

import random
from typing import Dict, List, Optional, Sequence, Set, Tuple

from ...core.chapter import Chapter
from ...logic.walkgraph import (
    DIRECTIONS,
    OPPOSITE,
    OPTIONAL_TYPES,
    WalkModel,
    arrival_cells,
    exit_cells,
    landing_regions,
)
from ...core.constants import NAV_BLOCKED
from .seams import SeamProfile, clean_seam, wall_ok

__all__ = ["LayoutSearch"]

Node = Tuple[int, int]
Edge = Tuple[Node, Node]


class _ModelState:
    """Incremental walk-graph bookkeeping for one walk model."""

    __slots__ = (
        "model", "regions", "exit_reg", "land", "zone", "live", "free",
        "adj", "radj", "quot", "support", "zone_nodes", "pair_cache",
    )

    def __init__(self, model: WalkModel) -> None:
        self.model = model
        self.regions = {}
        #: screen -> direction -> region id of each exit-line cell
        self.exit_reg: Dict[int, Dict[str, Tuple[int, ...]]] = {}
        #: screen -> side -> regions reached from each arrival-line cell
        self.land: Dict[int, Dict[str, Tuple[Tuple[int, ...], ...]]] = {}
        self.zone: Dict[Node, int] = {}
        self.live: Set[Node] = set()
        #: screen -> its live non-anchor nodes (may change zone)
        self.free: Dict[int, List[Node]] = {}
        self.adj: Dict[Node, Dict[Node, int]] = {}
        self.radj: Dict[Node, Dict[Node, int]] = {}
        self.quot: Dict[Tuple[int, int], int] = {}
        self.support: frozenset = frozenset()
        self.zone_nodes: Dict[int, List[Node]] = {}
        self.pair_cache: Dict[Tuple[int, str, int, int], Tuple[Edge, ...]] = {}


class LayoutSearch:
    """Randomized local search over one chapter's layout."""

    def __init__(
        self,
        chapter: Chapter,
        analysis,                       # core.ChapterAnalysis
        nav: Dict[int, Dict[str, int]],
        profiles: Dict[int, SeamProfile],
        *,
        live: Dict[WalkModel, Set[Node]],
        anchors: Dict[WalkModel, Set[Node]],
        seam_tolerance: int = 0,
        cross_zone: bool = True,
    ) -> None:
        self.total = chapter.screen_count
        self.seam_tolerance = seam_tolerance
        self.cross_zone = cross_zone
        self.cuts: Set[int] = set(analysis.cuts)
        self.nav = nav
        self.profiles = profiles
        self.occ: List[int] = list(range(self.total))
        self.proposals = 0
        self.accepted = 0
        #: whether the last try_move got past the seam rule
        self.reached_graph = False

        # Slot graph: directed connections between map positions. ``beyond``
        # is the slot behind the destination on a left/right connection when
        # that is not simply the source again (see walkgraph: an embedded
        # landing can walk straight on through).
        self.edges: List[Tuple[int, str, int, int]] = []
        self.touch: Dict[int, List[int]] = {s: [] for s in range(self.total)}
        for a in range(self.total):
            for d in DIRECTIONS:
                b = nav[a][d]
                if not (0 <= b < self.total):
                    continue
                c = -1
                if d in ("left", "right"):
                    c = nav[b][OPPOSITE[d]]
                    if c == a or not (0 <= c < self.total):
                        c = -1
                eid = len(self.edges)
                self.edges.append((a, d, b, c))
                for slot in {a, b, c} - {-1}:
                    self.touch[slot].append(eid)

        # Sides of each slot with nothing beyond, and which screens may sit
        # against such a side.
        self.walls: Dict[int, List[str]] = {
            s: [d for d in DIRECTIONS if nav[s][d] == NAV_BLOCKED]
            for s in range(self.total)
        }
        self.wall_fit: Dict[int, Dict[str, bool]] = {
            p: {
                d: wall_ok(d, profiles[p], nav[p][d] == NAV_BLOCKED)
                for d in DIRECTIONS
            }
            for p in range(self.total)
        }

        self._seam_cache: Dict[Tuple[int, str, int], bool] = {}
        self.states: List[_ModelState] = []
        self._build_states(analysis, live, anchors)

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------

    def _build_states(
        self,
        analysis,
        live: Dict[WalkModel, Set[Node]],
        anchors: Dict[WalkModel, Set[Node]],
    ) -> None:
        # Terrain types that never occur in this chapter cannot tell two
        # models apart — keep one representative per distinct graph.
        present: Set[int] = set()
        any_model = next(iter(analysis.graphs))
        for reg in analysis.graphs[any_model].regions.values():
            present.update(t for t in reg.types if t in OPTIONAL_TYPES)

        for model, graph in analysis.graphs.items():
            if not model.extra <= present:
                continue
            st = _ModelState(model)
            st.regions = graph.regions
            for idx, reg in graph.regions.items():
                st.exit_reg[idx] = {
                    d: tuple(reg.exit_at(d, r, c) for (r, c) in exit_cells(d))
                    for d in DIRECTIONS
                }
                st.land[idx] = {
                    s: tuple(
                        landing_regions(reg, r, c, model.embedded)
                        for (r, c) in arrival_cells(s)
                    )
                    for s in DIRECTIONS
                }
            st.zone = dict(analysis.zones[model])     # labels are mutable
            st.live = live[model]
            for node in sorted(st.live):
                st.zone_nodes.setdefault(st.zone[node], []).append(node)
                if node not in anchors[model]:
                    st.free.setdefault(node[0], []).append(node)
            scratch_keys: Set[Tuple[int, int]] = set()
            scratch_zones: Set[int] = set()
            for (a, d, b, c) in self.edges:
                for (u, v) in self._pairs(st, a, d, b, c):
                    self._adj(st, u, v, 1)
                    self._quot(st, u, v, 1, scratch_keys, scratch_zones)
            st.support = frozenset(st.quot)
            self.states.append(st)

    def _pairs(
        self, st: _ModelState, src: int, d: str, dst: int, beyond: int
    ) -> Tuple[Edge, ...]:
        """Walk edges created by screen ``src`` leading ``d`` into ``dst``
        (with ``beyond`` behind it, or -1)."""
        key = (src, d, dst, beyond)
        pairs = st.pair_cache.get(key)
        if pairs is None:
            found: Set[Edge] = set()
            ex = st.exit_reg[src][d]
            side = OPPOSITE[d]
            land = st.land[dst][side]
            for x, targets in zip(ex, land):
                if x >= 0:
                    for y in targets:
                        found.add(((src, x), (dst, y)))
            if beyond >= 0 and st.model.embedded:
                dst_reg = st.regions[dst]
                through = st.regions[beyond]
                cells = arrival_cells(side)
                far = arrival_cells(d)
                for i, x in enumerate(ex):
                    if x >= 0 and dst_reg.at(*cells[i]) < 0:
                        for y in landing_regions(through, far[i][0], far[i][1], True):
                            found.add(((src, x), (beyond, y)))
            pairs = tuple(found)
            st.pair_cache[key] = pairs
        return pairs

    @staticmethod
    def _adj(st: _ModelState, u: Node, v: Node, n: int) -> None:
        row = st.adj.setdefault(u, {})
        c = row.get(v, 0) + n
        if c:
            row[v] = c
        else:
            del row[v]
        row = st.radj.setdefault(v, {})
        c = row.get(u, 0) + n
        if c:
            row[u] = c
        else:
            del row[u]

    @staticmethod
    def _quot(
        st: _ModelState, u: Node, v: Node, n: int,
        keys: Set[Tuple[int, int]], zones: Set[int],
    ) -> None:
        """Count edge ``u -> v`` under the CURRENT zone labels, noting which
        zone link (``keys``) or zone interior (``zones``) it belongs to."""
        if u not in st.live:
            return
        zu, zv = st.zone[u], st.zone[v]
        if zu == zv:
            zones.add(zu)
            return
        key = (zu, zv)
        c = st.quot.get(key, 0) + n
        if c:
            st.quot[key] = c
        else:
            del st.quot[key]
        keys.add(key)

    # ------------------------------------------------------------------
    # Checks
    # ------------------------------------------------------------------

    def _seam_fit(self, a: int, d: str, b: int, A: int, B: int) -> bool:
        """Would screens ``A`` and ``B`` make an acceptable seam on the slot
        connection ``a -d-> b``?"""
        pa, pb = self.profiles[A], self.profiles[B]
        side = OPPOSITE[d]
        if pa[d] == self.profiles[a][d] and pb[side] == self.profiles[b][side]:
            return True  # exactly the vanilla seam of this map position
        key = (A, d, B)
        ok = self._seam_cache.get(key)
        if ok is None:
            ok = clean_seam(d, pa, pb, self.seam_tolerance)
            self._seam_cache[key] = ok
        return ok

    def _seam_ok(self, a: int, d: str, b: int) -> bool:
        return self._seam_fit(a, d, b, self.occ[a], self.occ[b])

    def _grow_block(
        self, s: int, t: int, group_of: Dict[int, Sequence[int]], limit: int = 6
    ) -> Optional[List[Tuple[int, int]]]:
        """Grow the swap ``s <-> t`` into a block swap: wherever a seam
        around the swapped screens would not line up, take the neighbour
        along too (swapping it with the corresponding neighbour on the
        other side) — a corridor trades places with a corridor, a room and
        its antechamber with another such pair. Returns the moves, or None
        when no block of at most ``limit`` pairs works out."""
        occ, nav, total = self.occ, self.nav, self.total
        mate = {s: t, t: s}
        queue = [(s, t)]

        def fits(a: int, d: str, b: int) -> bool:
            return self._seam_fit(
                a, d, b, occ[mate.get(a, a)], occ[mate.get(b, b)]
            )

        while queue:
            a, b = queue.pop()
            for d in DIRECTIONS:
                back = OPPOSITE[d]
                for x, y in ((a, b), (b, a)):
                    x2 = nav[x][d]
                    if not (0 <= x2 < total):
                        continue
                    ok = fits(x, d, x2)
                    if ok and nav[x2][back] == x:
                        ok = fits(x2, back, x)
                    if ok:
                        continue
                    y2 = nav[y][d]
                    if x2 in mate or not (0 <= y2 < total) or y2 in mate or y2 == x2:
                        return None
                    group = group_of.get(x2)
                    if group is None or group_of.get(y2) is not group:
                        return None
                    mate[x2] = y2
                    mate[y2] = x2
                    if len(mate) > 2 * limit:
                        return None
                    queue.append((x2, y2))
        if len(mate) == 2:
            return None             # a plain swap; tried already
        return [(x, occ[y]) for x, y in mate.items()]

    def _zone_connected(self, st: _ModelState, zone: int) -> bool:
        nodes = st.zone_nodes.get(zone)
        if not nodes:
            return False          # a zone can never be emptied
        if len(nodes) == 1:
            return True
        zone_of = st.zone
        want = len(nodes)
        for table in (st.adj, st.radj):
            seen = {nodes[0]}
            stack = [nodes[0]]
            while stack:
                for nxt in table.get(stack.pop(), ()):
                    if nxt not in seen and zone_of[nxt] == zone:
                        seen.add(nxt)
                        stack.append(nxt)
            if len(seen) != want:
                return False
        return True

    def _relabel(
        self, st: _ModelState, nodes: Sequence[Node], was: Dict[Node, int]
    ) -> bool:
        """Give each moved filler node the label of the zone it is now
        directly connected to in both directions. Fails when a node has no
        such neighbour, or neighbours in two different zones."""
        zone = st.zone
        for n in nodes:
            was[n] = zone[n]
            st.zone_nodes[zone[n]].remove(n)
            zone[n] = -1
        todo = list(nodes)
        while todo:
            rest: List[Node] = []
            for n in todo:
                out, inn = st.adj.get(n), st.radj.get(n)
                label = -1
                if out and inn:
                    for m in out:
                        if m not in inn or m[0] in self.cuts or m not in st.live:
                            continue
                        zm = zone[m]
                        if zm == -1:
                            continue
                        if label == -1:
                            label = zm
                        elif label != zm:
                            return False      # would weld two zones together
                if label == -1:
                    rest.append(n)
                else:
                    zone[n] = label
                    st.zone_nodes[label].append(n)
            if len(rest) == len(todo):
                return False                  # dangling: joins no zone
            todo = rest
        return True

    def _unlabel(self, st: _ModelState, was: Dict[Node, int]) -> None:
        zone = st.zone
        for n, old in was.items():
            if zone[n] != -1:
                st.zone_nodes[zone[n]].remove(n)
            zone[n] = old
            st.zone_nodes[old].append(n)

    def _apply(
        self,
        st: _ModelState,
        olds: List[Edge],
        news: List[Edge],
        pieces: Sequence[int],
    ) -> Optional[Dict[Node, int]]:
        """Replace walk edges ``olds`` by ``news`` in ``st``. Returns the
        relabelling record when the zone invariant still holds; otherwise
        restores ``st`` and returns None."""
        keys: Set[Tuple[int, int]] = set()
        zones: Set[int] = set()
        for (u, v) in olds:
            self._quot(st, u, v, -1, keys, zones)
            self._adj(st, u, v, -1)
        for (u, v) in news:
            self._adj(st, u, v, 1)

        was: Dict[Node, int] = {}
        ok = True
        if self.cross_zone:
            nodes = [n for piece in pieces for n in st.free.get(piece, ())]
            if nodes:
                ok = self._relabel(st, nodes, was)
        counted = False
        if ok:
            for (u, v) in news:
                self._quot(st, u, v, 1, keys, zones)
            counted = True
            zones.update(was.values())
            zones.update(st.zone[n] for n in was)
            ok = all((k in st.quot) == (k in st.support) for k in keys) and all(
                self._zone_connected(st, z) for z in zones
            )
        if ok:
            return was
        self._revert(st, olds, news, was, counted)
        return None

    def _revert(
        self,
        st: _ModelState,
        olds: List[Edge],
        news: List[Edge],
        was: Dict[Node, int],
        counted: bool = True,
    ) -> None:
        scratch_keys: Set[Tuple[int, int]] = set()
        scratch_zones: Set[int] = set()
        if counted:
            for (u, v) in news:
                self._quot(st, u, v, -1, scratch_keys, scratch_zones)
        self._unlabel(st, was)
        for (u, v) in news:
            self._adj(st, u, v, -1)
        for (u, v) in olds:
            self._adj(st, u, v, 1)
            self._quot(st, u, v, 1, scratch_keys, scratch_zones)

    # ------------------------------------------------------------------
    # Moves
    # ------------------------------------------------------------------

    def try_move(self, moves: Sequence[Tuple[int, int]]) -> bool:
        """Apply ``(slot, new occupant)`` pairs — together a permutation of
        the occupants of those slots — if the result keeps both invariants.
        Returns whether the move was kept."""
        self.proposals += 1
        self.reached_graph = False
        occ = self.occ
        before = {slot: occ[slot] for slot, _ in moves}
        pieces = list(before.values())
        eids: Set[int] = set()
        for slot in before:
            eids.update(self.touch[slot])

        def undo() -> None:
            for slot, piece in before.items():
                occ[slot] = piece

        for slot, piece in moves:
            occ[slot] = piece
            fit = self.wall_fit[piece]
            for d in self.walls[slot]:
                if not fit[d]:
                    undo()
                    return False
        for eid in eids:
            a, d, b, _c = self.edges[eid]
            if not self._seam_ok(a, d, b):
                undo()
                return False

        self.reached_graph = True
        applied: List[Tuple[_ModelState, List[Edge], List[Edge], Dict[Node, int]]] = []
        for st in self.states:
            olds: List[Edge] = []
            news: List[Edge] = []
            for eid in eids:
                a, d, b, c = self.edges[eid]
                olds.extend(self._pairs(
                    st,
                    before.get(a, occ[a]),
                    d,
                    before.get(b, occ[b]),
                    -1 if c < 0 else before.get(c, occ[c]),
                ))
                news.extend(
                    self._pairs(st, occ[a], d, occ[b], -1 if c < 0 else occ[c])
                )
            was = self._apply(st, olds, news, pieces)
            if was is None:
                for done, o, n, w in reversed(applied):
                    self._revert(done, o, n, w)
                undo()
                return False
            applied.append((st, olds, news, was))
        self.accepted += 1
        return True

    def try_swap(self, s: int, t: int) -> bool:
        return self.try_move([(s, self.occ[t]), (t, self.occ[s])])

    def displaced(self) -> int:
        return sum(1 for slot, piece in enumerate(self.occ) if slot != piece)

    # ------------------------------------------------------------------
    # Driver
    # ------------------------------------------------------------------

    def run(
        self,
        groups: Sequence[Sequence[int]],
        rng: random.Random,
        *,
        rounds: int = 3,
        tries: int = 12,
        intensity: float = 1.0,
    ) -> None:
        """Shuffle inside each candidate group. ``groups`` are lists of
        slots whose occupants may trade places at all (same door layout and
        look); the invariants decide which trades are kept.

        For every screen that is still at home, every partner of its group
        is tried in random order — the seam rule weeds most out at once —
        until a move is kept or ``tries`` of them have failed the (more
        expensive) zone check.
        """
        group_of: Dict[int, Sequence[int]] = {}
        for group in groups:
            if len(group) >= 2:
                for slot in group:
                    group_of[slot] = group
        slots = sorted(group_of)
        if intensity < 1.0:
            slots = [s for s in slots if rng.random() < intensity]
        occ = self.occ

        def attempt(candidates) -> bool:
            failed = 0
            for moves in candidates:
                # Never undo progress: a move must not put a screen back home.
                if any(slot == piece for slot, piece in moves):
                    continue
                if self.try_move(moves):
                    return True
                if self.reached_graph:
                    failed += 1
                    if failed >= tries:
                        break
            return False

        def swaps(s: int):
            for t in rng.sample(group_of[s], len(group_of[s])):
                if t != s:
                    yield [(s, occ[t]), (t, occ[s])]

        def blocks(s: int):
            for t in rng.sample(group_of[s], len(group_of[s])):
                if t != s:
                    moves = self._grow_block(s, t, group_of)
                    if moves:
                        yield moves

        def rotations(s: int):
            group = group_of[s]
            if len(group) < 3:
                return
            for _ in range(4 * tries):
                t = group[rng.randrange(len(group))]
                u = group[rng.randrange(len(group))]
                if len({s, t, u}) == 3:
                    yield [(s, occ[t]), (t, occ[u]), (u, occ[s])]

        for rnd in range(rounds):
            order = slots[:]
            rng.shuffle(order)
            for s in order:
                # Later rounds concentrate on screens that are still home.
                if rnd and occ[s] != s:
                    continue
                if attempt(swaps(s)) or attempt(blocks(s)):
                    continue
                attempt(rotations(s))
