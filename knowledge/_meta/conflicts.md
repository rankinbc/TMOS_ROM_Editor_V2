# Data Conflicts Log

**Last Updated**: 2026-12-25

---

## Overview

This document tracks conflicts between data sources. Conflicts should be resolved through hex verification when possible.

---

## Active Conflicts

### CONFLICT-001: TileType Hex Values

**Status**: UNRESOLVED
**Discovered**: 2026-01-24
**Priority**: LOW (does not block randomizer development)

| Tile | AI Docs Value | Romhack3 Value |
|------|---------------|----------------|
| WaterTopEdge | `0x6F` | `0x44` |
| DesertTrees | `0x23` | `0x6F` |

**Sources**:
- AI Docs: `TMOS AI Docs/WorldScreenInfo.md`
- Romhack3: `Tmos.Romhacks.Library/Enum/TileType.cs`

**Analysis**:
- Romhack3 is working C# code, suggesting higher reliability
- AI Docs may have transcription error
- Both values are documented in [enums/tiles.md](../enums/tiles.md)

**Resolution Plan**:
1. Open ROM in hex editor
2. Find tile definition table at `$011B0B`
3. Verify actual byte values for these tile types
4. Update knowledgebase with verified values

---

## Resolved Conflicts

### CONFLICT-000: TileSection Count

**Status**: RESOLVED
**Resolution Date**: 2026-01-24

| Source | Value |
|--------|-------|
| TMOS-Rom-Editor-2 | 940 TileSections |
| TMOS_Romhack3 | 471 TileSections |

**Resolution**:
- TMOS_Romhack3 value of 471 is correct
- TMOS-Rom-Editor-2 may have counted both banks separately (471 + 469 = 940)
- Using 471 as authoritative count

---

### CONFLICT-002: Collision Granularity (tile vs mini-tile)

**Status**: RESOLVED
**Resolution Date**: 2026-12-25

| Source | Claim |
|--------|-------|
| `enums/tiles.md`, `systems/randomization-strategy.md` Part 2, `validation/tiles/categories.py` | Collision is a property of the 32 px tile (hand-made walkable / collidable / hazard lists) |
| RETMOS disassembly, bank 4 `$825A` | Collision is the high nibble of the per-mini-tile attribute byte at `$99FB`, looked up per 16 px cell from the live map at `$0500` |

**Resolution**:
- The disassembly is correct. Verified on the running game: the ROM-derived
  16 x 12 grid equals the live map on 130 of 131 chapter 1 screens (the
  131st had an opened door), and 4,716 of 4,716 attempts to walk into a
  solid cell were refused.
- The tile-level lists read every dungeon doorway as solid, which is why
  reachability built on them was wrong.
- Authoritative description: [../systems/collision.md](../systems/collision.md).

---

### CONFLICT-003: Position Byte Nibble Order

**Status**: RESOLVED
**Resolution Date**: 2026-12-25

| Source | Claim |
|--------|-------|
| RETMOS label on bank 4 `$826B`, `docs/randomizer_handoff.md` | `$0605` / ExitPosition: high nibble = X column, low nibble = Y row |
| The code at `$826B` itself (`AND #$F0 / ORA #$08 -> $0602` = Y) and the emulator | high nibble = **row**, low nibble = **column** |

**Resolution**:
- High nibble is the row. In the emulator the player starts chapter 1 at
  `$0605 = $57` standing in row 5, column 7; walking down increases the
  high nibble.
- `strategies/organic/exitpos.py::_exit_to_tile` still uses the transposed
  order. It is not used by the default (cohesive) strategy; left as is and
  noted here.

---

### CONFLICT-004: Where a Chapter Starts

**Status**: RESOLVED
**Resolution Date**: 2026-12-25

| Source | Value | What it is |
|--------|-------|------------|
| `core/constants.py` `CHAPTER_START_SCREENS` | `(4, 9, 14, 19, 24)` | warp data `$BB1F` record 0 (password system) |
| `core/constants.py` `CHAPTER_RESPAWN_SCREENS`, bank 4 table `$8136` (file `0x10146`) | `(0x63, 0x09, 0x01, 0x26, 0x20)` | screen the player is dropped on at chapter start and after dying |

**Resolution**:
- Both constants are real, but only the second is where the player starts
  walking: the emulator drops the player on screen `0x63` at the start of
  chapter 1 and again after dying.
- `logic/progression.py` starts its reachability search from
  `CHAPTER_START_SCREENS`, which is the wrong one for that purpose. It is
  only used by the older strategies and was not changed; the cohesive
  strategy starts from `CHAPTER_RESPAWN_SCREENS`.

---

### CONFLICT-005: Leaving a Screen — Stand on the Edge Row, or Step Into It

**Status**: RESOLVED
**Resolution Date**: 2026-12-25

| Source | Claim |
|--------|-------|
| `logic/walkgraph.py` as first written (a reading of the edge-walk code at bank 5 `$AD65`, not checked in an emulator) | the player stands in row 11 (row 1, column 15, column 0) and then walks off |
| Emulator frame logs, chapter 1 screens `0x18` / `0x15` | the player crosses the moment they would step into that row or column; with no neighbour the step is refused; rows 1 and 11 are never stood on |

**Resolution**:
- The emulator is right. Where a crossing leads (row 11 -> row 2, row 1 ->
  row 10, column 15 -> column 0, column 0 -> column 15) is unchanged; what
  changes is which edge cells are usable exits: one is usable only if the
  player can step or jump into it from inside the screen.
- `logic/walkgraph.py` now carries both readings (`WalkModel.edge_rows`) and
  the cohesive randomizer requires its invariant under both.
- Details: [collision.md](../systems/collision.md), section 6.

---

## Conflict Resolution Process

### When Conflicts Are Found
1. Document in this file with unique ID
2. Note both values in relevant knowledgebase files
3. Add to resolution queue

### To Resolve
1. Hex-verify in ROM when possible
2. Test in emulator if runtime behavior
3. Update all affected documents
4. Move to "Resolved Conflicts" section

---

## Related Documents

- [sources.md](sources.md) - Source reliability ratings
- [confidence-guide.md](confidence-guide.md) - Confidence level definitions
