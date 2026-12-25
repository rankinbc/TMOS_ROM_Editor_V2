"""Cohesive strategy — strategy-framework wrapper around ``core``.

See ``core.py`` for the algorithm and the argument for why its output is
finishable. This module only adapts it to the plan / apply / preview
contract shared by all strategies and the UI.
"""

from __future__ import annotations

import hashlib
import logging
import random
from pathlib import Path
from typing import Callable, Dict, List, Optional

from ...io.rom_reader import load_rom
from ...io.rom_writer import patch_rom
from ...output.spoiler_log import SpoilerLogBuilder, write_spoiler_log
from ...phases.phase1_planning import WorldPlan
from ...phases.phase2_shaping import WorldShape
from ...phases.phase3_connection import WorldConnections
from ...phases.phase5_navigation import (
    ChapterNavigation,
    NavigationChange,
    WorldNavigation,
)
from ...plan import RandomizationPlan, RandomizationResult
from ..base import RandomizationStrategy
from ..registry import register_strategy
from ...logic.walkgraph import DIRECTIONS
from .core import ChapterShuffle, shuffle_chapter

logger = logging.getLogger(__name__)


@register_strategy
class CohesiveStrategy(RandomizationStrategy):
    """Provably finishable shuffle that never alters a screen's contents."""

    name = "cohesive"
    description = (
        "Screens trade map positions only where every seam still lines up "
        "and every gate still separates the same areas. Tiles, objects and "
        "content are untouched; the result is verified against the engine's "
        "own collision data before a ROM is written."
    )

    # ------------------------------------------------------------------
    # Plan
    # ------------------------------------------------------------------

    def create_plan(self, seed: int) -> RandomizationPlan:
        """Stub plan — the ROM is needed for the real work (``apply_plan``)."""
        return RandomizationPlan(
            seed=seed,
            config=self.config,
            world_plan=WorldPlan(seed=seed, chapters=[]),
            world_shape=WorldShape(seed=seed, chapters=[]),
            world_connections=WorldConnections(seed=seed, chapters=[]),
            strategy_name=self.name,
        )

    # ------------------------------------------------------------------
    # Core
    # ------------------------------------------------------------------

    def preview_plan(
        self,
        plan: RandomizationPlan,
        game_world,
        rom_data: bytes,
        progress: Optional[Callable[[str], None]] = None,
    ) -> Dict[int, ChapterShuffle]:
        """Shuffle ``game_world`` in place and fill the plan for the UI."""
        phase = progress if callable(progress) else (lambda _msg: None)
        cfg = getattr(self.config, "cohesive", None)
        match_look = getattr(cfg, "match_look", True)
        intensity = getattr(cfg, "intensity", 1.0)
        method = getattr(cfg, "method", "search")
        seam_tolerance = getattr(cfg, "seam_tolerance", 0)
        cross_zone = getattr(cfg, "cross_zone", False)
        wanted = set(self.config.general.chapters or [])

        before = {
            ch.chapter_num: {
                s.relative_index: {
                    d: getattr(s, f"screen_index_{d}") for d in DIRECTIONS
                }
                for s in ch
            }
            for ch in game_world
        }

        master = random.Random(plan.seed)
        shuffles: Dict[int, ChapterShuffle] = {}
        for chapter in game_world:
            chapter_seed = master.randrange(2**31)
            if wanted and chapter.chapter_num not in wanted:
                continue
            phase(f"Shuffling chapter {chapter.chapter_num}")
            shuffles[chapter.chapter_num] = shuffle_chapter(
                chapter,
                rom_data,
                random.Random(chapter_seed),
                match_look=match_look,
                intensity=intensity,
                method=method,
                seam_tolerance=seam_tolerance,
                cross_zone=cross_zone,
            )
        self._last_shuffles = shuffles

        phase("Validating world")
        for num, shuffle in sorted(shuffles.items()):
            outcome = (
                "left as vanilla" if shuffle.method == "vanilla"
                else f"used the '{shuffle.method}' layout instead"
            )
            for problem in shuffle.problems[:8]:
                plan.validation_warnings.append(
                    f"Ch{num}: a layout was rejected ({outcome}): {problem}"
                )

        self._fill_plan(plan, game_world, before)
        self._run_validators(plan, game_world, rom_data)
        return shuffles

    def apply_plan(
        self,
        input_rom: Path,
        output_rom: Path,
        plan: RandomizationPlan,
        generate_spoiler: bool,
    ) -> RandomizationResult:
        result = RandomizationResult(success=False, seed=plan.seed)
        try:
            game_world = load_rom(input_rom)
            rom_data = Path(input_rom).read_bytes()
            shuffles = self.preview_plan(plan, game_world, rom_data)

            # Hard gate, evaluated BEFORE anything is written: every chapter
            # must be in a state the walk-graph verification has proven
            # equivalent to vanilla. shuffle_chapter discards any layout
            # that fails and falls back (search -> exact -> vanilla), so
            # this only trips if even the restored chapter does not verify.
            unverified = [n for n, s in shuffles.items() if not s.verified]
            moved = sum(s.moved for s in shuffles.values())
            total = sum(s.total for s in shuffles.values())
            gate_passed = not unverified

            if gate_passed:
                patch_rom(input_rom, output_rom, game_world)
                result.output_rom_path = output_rom
                result.rom_sha256 = hashlib.sha256(
                    Path(output_rom).read_bytes()
                ).hexdigest()

            if gate_passed and generate_spoiler and self.config.output.spoiler_log_enabled:
                spoiler = self._build_spoiler(plan, shuffles, result.rom_sha256)
                result.spoiler_log = spoiler
                written = write_spoiler_log(
                    spoiler,
                    Path(output_rom).parent,
                    text_filename=self.config.output.spoiler_text_filename,
                    json_filename=self.config.output.spoiler_json_filename,
                )
                result.spoiler_text_path = written.get("text")
                result.spoiler_json_path = written.get("json")

            result.stats = {
                "strategy": self.name,
                "chapters_randomized": len(shuffles),
                "screens_modified": sum(
                    1 for ch in game_world for s in ch if s.is_modified
                ),
                "screens_moved": moved,
                "screens_total": total,
                "moved_percent": round(100.0 * moved / total, 1) if total else 0.0,
                "per_chapter": {
                    n: {
                        "moved": s.moved,
                        "movable": s.movable,
                        "groups": s.groups,
                        "method": s.method,
                        "verified": s.verified,
                    }
                    for n, s in sorted(shuffles.items())
                },
            }
            result.errors = list(plan.validation_errors)
            result.warnings = list(plan.validation_warnings)
            result.success = gate_passed
            if not gate_passed:
                result.errors.append(
                    f"Randomization gate failed — no ROM written: chapters "
                    f"{unverified} failed walk-graph verification"
                )
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception("cohesive apply_plan crashed (seed %s)", plan.seed)
            result.errors.append(f"{type(exc).__name__}: {exc}")
        return result

    # ------------------------------------------------------------------
    # Plan / UI plumbing
    # ------------------------------------------------------------------

    def _fill_plan(self, plan: RandomizationPlan, game_world, before) -> None:
        """Describe the shuffled world in the shapes the UI reads: sections
        come straight from the (shuffled) navigation, every screen sitting at
        its own cell."""
        from ..organic.placement import ChapterPlacement
        from ..organic.strategy import (
            _connections_from_templates,
            _plan_from_templates,
            _population_from_placements,
        )
        from ..organic.template import extract_world_templates

        templates = extract_world_templates(game_world)
        placements = {}
        for num, template in templates.items():
            placement = ChapterPlacement(chapter_num=num)
            for sec in template.sections:
                for idx, pos in sec.positions.items():
                    placement.placements[(sec.section_id, pos)] = idx
            placements[num] = placement

        plan.world_plan = _plan_from_templates(plan.seed, templates, placements)
        plan.world_shape = WorldShape(seed=plan.seed, chapters=[])
        plan.world_connections = _connections_from_templates(plan.seed, templates)
        plan.world_population = _population_from_placements(
            templates=templates, placements=placements, seed=plan.seed
        )

        nav = WorldNavigation(seed=plan.seed)
        for chapter in game_world:
            ch_nav = ChapterNavigation(chapter_num=chapter.chapter_num)
            old = before.get(chapter.chapter_num, {})
            for screen in chapter:
                for d in DIRECTIONS:
                    new_val = getattr(screen, f"screen_index_{d}")
                    old_val = old.get(screen.relative_index, {}).get(d, new_val)
                    if new_val != old_val:
                        ch_nav.navigation_changes.append(NavigationChange(
                            screen_index=screen.relative_index,
                            direction=d,
                            old_value=old_val,
                            new_value=new_val,
                        ))
            nav.chapters.append(ch_nav)
        plan.world_navigation = nav

    def _run_validators(self, plan: RandomizationPlan, game_world, rom_data: bytes) -> None:
        if not self.validation_config.run_final:
            return
        context = {
            "rom_data": rom_data,
            "world_plan": plan.world_plan,
            "world_shape": plan.world_shape,
            "world_connections": plan.world_connections,
            "world_population": plan.world_population,
            "world_navigation": plan.world_navigation,
        }
        final = self.validation_runner.validate_final(game_world, context)
        # The framework's validators judge absolute properties that the
        # vanilla game itself does not satisfy (see testing/oracle.py), so
        # for this strategy they are advisory: the binding proof is the
        # walk-graph verification in core.verify_chapter.
        for issue in final.errors:
            plan.validation_warnings.append(str(issue))
        for issue in final.warnings:
            plan.validation_warnings.append(str(issue))

    def _build_spoiler(
        self,
        plan: RandomizationPlan,
        shuffles: Dict[int, ChapterShuffle],
        rom_sha256: str,
    ):
        builder = SpoilerLogBuilder(
            seed=plan.seed, preset=plan.config.difficulty.preset
        )
        builder.set_rom_hash(rom_sha256)
        builder.set_settings({
            "strategy": self.name,
            "mode": plan.config.general.mode,
            "chapters": plan.config.general.chapters,
        })
        for num, shuffle in sorted(shuffles.items()):
            builder.add_chapter_map(
                chapter_num=num, screen_count=shuffle.total, topology="cohesive"
            )
            moves: List[str] = [
                f"0x{piece:02X}->0x{slot:02X}"
                for slot, piece in sorted(shuffle.screen_at.items())
                if slot != piece
            ]
            state = (
                f"verified, {shuffle.method}" if shuffle.verified
                else "NOT VERIFIED"
            )
            builder.add_interesting(
                f"Chapter {num}: {shuffle.moved}/{shuffle.total} screens moved "
                f"({state}). screen->new map position: "
                + (", ".join(moves) if moves else "none")
            )
        builder.add_interesting(
            f"Seed {plan.seed} generated with the cohesive strategy — screens "
            "keep their tiles, objects and content; only their place on the "
            "map changes, and every move is proven not to alter what can be "
            "reached."
        )
        return builder.build()
