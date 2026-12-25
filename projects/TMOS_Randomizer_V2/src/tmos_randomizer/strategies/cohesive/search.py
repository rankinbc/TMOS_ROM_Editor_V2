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
   and their vanilla zone labels stay meaningful while screens move. Both
   conditions are checked incrementally (only the handful of connections a
   move touches change), which is what makes thousands of trial moves per
   second possible.

Moves: pair swaps, three-way rotations, and *domino* swaps (two adjacent
screens trade places with another adjacent pair, taking their shared seam
with them — the only way to move screens whose seam with a neighbour is
unique).

The caller re-verifies the final layout from scratch (``core.verify_chapter``)
— this module is the fast path, not the proof.
"""

from __future__ import annotations

import random
from typing import Dict, List, Sequence, Set, Tuple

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
from .seams import SeamProfile, clean_seam

__all__ = ["LayoutSearch"]

Node = Tuple[int, int]
Edge = Tuple[Node, Node]


class _ModelState:
    """Incremental walk-graph bookkeeping for one walk model."""

    __slots__ = (
        "model", "regions", "exit_reg", "land", "zone", "live", "adj", "radj",
        "quot", "support", "zone_nodes", "pair_cache",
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
        live: Dict[WalkModel, Set[Node]],
        seam_tolerance: int = 0,
    ) -> None:
        self.total = chapter.screen_count
        self.seam_tolerance = seam_tolerance
        self.nav = nav
        self.profiles = profiles
        self.occ: List[int] = list(range(self.total))
        self.proposals = 0
        self.accepted = 0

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

        self._seam_cache: Dict[Tuple[int, str, int], bool] = {}
        self.states: List[_ModelState] = []
        self._build_states(analysis, live)

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------

    def _build_states(self, analysis, live: Dict[WalkModel, Set[Node]]) -> None:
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
                    d: tuple(reg.at(r, c) for (r, c) in exit_cells(d))
                    for d in DIRECTIONS
                }
                st.land[idx] = {
                    s: tuple(
                        landing_regions(reg, r, c, model.embedded)
                        for (r, c) in arrival_cells(s)
                    )
                    for s in DIRECTIONS
                }
            st.zone = analysis.zones[model]
            st.live = live[model]
            for node in sorted(st.live):
                st.zone_nodes.setdefault(st.zone[node], []).append(node)
            for (a, d, b, c) in self.edges:
                for (u, v) in self._pairs(st, a, d, b, c):
                    self._bump(st, u, v, 1)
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
    def _bump(st: _ModelState, u: Node, v: Node, n: int) -> None:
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
        if u in st.live:
            zu, zv = st.zone[u], st.zone[v]
            if zu != zv:
                key = (zu, zv)
                c = st.quot.get(key, 0) + n
                if c:
                    st.quot[key] = c
                else:
                    del st.quot[key]

    # ------------------------------------------------------------------
    # Checks
    # ------------------------------------------------------------------

    def _seam_ok(self, a: int, d: str, b: int) -> bool:
        A, B = self.occ[a], self.occ[b]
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

    def _zone_connected(self, st: _ModelState, zone: int) -> bool:
        nodes = st.zone_nodes.get(zone)
        if not nodes or len(nodes) == 1:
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

    def _graph_ok(self, st: _ModelState, delta: Dict[Edge, int]) -> bool:
        zones: Set[int] = set()
        for (u, v) in delta:
            if u not in st.live:
                continue
            zu, zv = st.zone[u], st.zone[v]
            if zu == zv:
                zones.add(zu)
            elif ((zu, zv) in st.quot) != ((zu, zv) in st.support):
                return False      # a zone link appeared or disappeared
        for zone in zones:
            if not self._zone_connected(st, zone):
                return False
        return True

    # ------------------------------------------------------------------
    # Moves
    # ------------------------------------------------------------------

    def try_move(self, moves: Sequence[Tuple[int, int]]) -> bool:
        """Apply ``(slot, new occupant)`` pairs — together a permutation of
        the occupants of those slots — if the result keeps both invariants.
        Returns whether the move was kept."""
        self.proposals += 1
        occ = self.occ
        before = {slot: occ[slot] for slot, _ in moves}
        eids: Set[int] = set()
        for slot in before:
            eids.update(self.touch[slot])

        def undo() -> None:
            for slot, piece in before.items():
                occ[slot] = piece

        for slot, piece in moves:
            occ[slot] = piece
        for eid in eids:
            a, d, b, _c = self.edges[eid]
            if not self._seam_ok(a, d, b):
                undo()
                return False

        applied: List[Tuple[_ModelState, Dict[Edge, int]]] = []
        ok = True
        for st in self.states:
            delta: Dict[Edge, int] = {}
            for eid in eids:
                a, d, b, c = self.edges[eid]
                old = self._pairs(
                    st,
                    before.get(a, occ[a]),
                    d,
                    before.get(b, occ[b]),
                    -1 if c < 0 else before.get(c, occ[c]),
                )
                new = self._pairs(st, occ[a], d, occ[b], -1 if c < 0 else occ[c])
                if old is new:
                    continue
                for e in old:
                    delta[e] = delta.get(e, 0) - 1
                for e in new:
                    delta[e] = delta.get(e, 0) + 1
            delta = {e: n for e, n in delta.items() if n}
            if not delta:
                continue
            for (u, v), n in delta.items():
                self._bump(st, u, v, n)
            applied.append((st, delta))
            if not self._graph_ok(st, delta):
                ok = False
                break

        if not ok:
            for st, delta in applied:
                for (u, v), n in delta.items():
                    self._bump(st, u, v, -n)
            undo()
            return False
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
        tries: int = 10,
        intensity: float = 1.0,
    ) -> None:
        """Shuffle inside each candidate group. ``groups`` are lists of
        slots whose occupants may trade places at all (same connection
        shape and look); the invariants decide which trades are kept."""
        group_of: Dict[int, Sequence[int]] = {}
        for group in groups:
            if len(group) >= 2:
                for slot in group:
                    group_of[slot] = group
        slots = sorted(group_of)
        if intensity < 1.0:
            slots = [s for s in slots if rng.random() < intensity]
        occ = self.occ

        def sends_home(moves: Sequence[Tuple[int, int]]) -> bool:
            # Never undo progress: a move must not put a screen back home.
            return any(slot == piece for slot, piece in moves)

        def pick(group: Sequence[int]) -> int:
            return group[rng.randrange(len(group))]

        for rnd in range(rounds):
            order = slots[:]
            rng.shuffle(order)
            for s in order:
                # Later rounds concentrate on screens that are still home.
                if rnd and occ[s] != s:
                    continue
                group = group_of[s]
                done = False

                # 1. plain swap
                for _ in range(tries):
                    t = pick(group)
                    if t == s:
                        continue
                    moves = [(s, occ[t]), (t, occ[s])]
                    if not sends_home(moves) and self.try_move(moves):
                        done = True
                        break
                if done:
                    continue

                # 2. domino: s and a neighbour trade with another such pair
                for d in rng.sample(DIRECTIONS, len(DIRECTIONS)):
                    s2 = self.nav[s][d]
                    if s2 == s or s2 not in group_of:
                        continue
                    group2 = group_of[s2]
                    for _ in range(tries):
                        t = pick(group)
                        t2 = self.nav[t][d]
                        if t2 not in group_of or group_of[t2] is not group2:
                            continue
                        if len({s, s2, t, t2}) != 4:
                            continue
                        moves = [
                            (s, occ[t]), (t, occ[s]),
                            (s2, occ[t2]), (t2, occ[s2]),
                        ]
                        if not sends_home(moves) and self.try_move(moves):
                            done = True
                            break
                    if done:
                        break
                if done or len(group) < 3:
                    continue

                # 3. three-way rotation
                for _ in range(tries):
                    t, u = pick(group), pick(group)
                    if len({s, t, u}) != 3:
                        continue
                    moves = [(s, occ[t]), (t, occ[u]), (u, occ[s])]
                    if not sends_home(moves) and self.try_move(moves):
                        break
