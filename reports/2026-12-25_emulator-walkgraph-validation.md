# Walk Graph vs. the Running Game — Emulator Validation

**Date:** 2026-12-25
**Purpose:** Check the model behind the `cohesive` randomizer against what the game engine actually does, on the original ROM and on randomized ROMs.
**ROM:** `TMOS_ORIGINAL.nes`, md5 `b3236db14c87f375e5f24a5b9b79f071`
**Emulator:** nes-py 9.0.1, driven from Python (frame stepping, controller input, RAM read/write)
**Scope:** chapter 1 (131 screens), the only chapter reachable from a fresh boot
**Reproduce:** `python util/check-edges-emulator.py --rom ROM.nes [--vanilla TMOS_ORIGINAL.nes]` reruns sections 1-3. Sections 4-7 were one-off scripts and are not in the repository.

---

## Method

The game is booted to the first playable screen (`0x63`). To put the player
on an arbitrary screen, the RAM copy of one of the current screen's nav bytes
(`$B4-$B7`) is overwritten and the player is walked off that edge, so the
target screen is loaded by the game's own transition code. The player is then
placed on a chosen cell by writing `$0602` / `$0603` / `$0605`, input is held,
and the result is read back from RAM (`$AB` screen, `$0605` cell,
`$0500-$05BF` live map).

Screens whose Event byte opens a dialogue on entry freeze input for the
harness and are skipped (16 of 131); 2 more could not be entered with the
nav-poke trick.

---

## Results

### 1. Collision map

| Check | Result |
|-------|--------|
| Live map (`$0500`) equals the grid built from ROM, read right after entering | 113 of 113 screens |
| Same, entering each screen from all four sides | 130 of 131 screens identical; on the 131st (`0x4E`) a door had opened (section 6) |

### 2. Screen-edge crossings, original ROM

| Check | Result |
|-------|--------|
| Arrival cell walkable: screen named by the nav byte loaded, player on the predicted cell | 488 of 488 |
| Arrival cell solid: transition still happens, player placed inside the solid cell | 48 of 48 |

### 3. Screen-edge crossings, randomized ROM (seed 7, default settings)

| Check | Result |
|-------|--------|
| Arrival cell walkable: as predicted | 488 of 488 |
| Arrival cell solid: as predicted | 54 of 54 |
| Of those, crossings over an edge the randomizer re-wired: new neighbour loaded, player on the predicted cell | 173 of 173 |
| Live map equals the ROM grid | 113 of 113 screens |

Reading the same ROM back from disk: the map data differs from the original
in nav bytes only (597 bytes), and all five chapters have the original walk
signature with every node pinned.

### 4. Free play

Four runs of 150,000 frames with a random bounce walker on the original ROM.

| Check | Result |
|-------|--------|
| Screen transitions that went to the nav-byte neighbour at the predicted cell | 1,313 of 1,317 |
| The other 4 | 2 respawns after dying (to `0x63`), 2 crossings made mid-jump (the cell byte follows the jump arc) |

### 5. Walking and jumping

| Check | Result |
|-------|--------|
| Walk from a walkable cell into a neighbouring solid cell (115 screens) | refused 4,716 of 4,716 |
| Jump over one solid cell onto plain ground | landed 14 of 14 |
| Jump over one solid cell onto water (type `$6`) | landed 6 of 6 |
| Jump against two solid cells | refused 12 of 12 |
| Jump from the second row/column in when the edge cell is solid | refused 14 of 14 |

A jump moves the player exactly 32 px at 1 px per frame; the shadow sprite
(entity slot 1) crosses the solid cell on the ground.

### 6. Doors

Rooms `0x4D` and `0x4E` have a shut door in the top wall (solid in ROM under
the arch). Watching the live map for 420 frames after entering:

| Entered | Live map |
|---------|----------|
| through that door, from the room above | after about 150 frames cells (2,7) (2,8) become doorway (`$C`), (3,7) (3,8) become plain ground |
| from below, left or right | unchanged |

With the door open the player walks from the room up through the frame into
the room above. What opens the door for a player already inside was not
determined.

### 7. Randomizer runs (no emulator)

| Check | Result |
|-------|--------|
| 300 seeds, default settings: chapters verified | 1,500 of 1,500, 0 problems |
| Screens moved per seed | 180 of 739, every seed |
| Distinct layouts | 300 of 300 |
| 40 seeds, `seam_tolerance: 4` | 200 of 200 chapters verified, 222-228 screens moved |

---

## What this changed in the model

| Finding | Change |
|---------|--------|
| Jumps clear a one-cell obstacle | walk-graph regions now join across one cell |
| Solid arrivals are real | kept as a model variant; the "embedded" variant is the engine's behaviour |
| Doors open by patching the live map | the default invariant now pins every part of every screen to its zone, so it holds whatever opens inside a screen; a test adds random within-screen connections to the original and the shuffled graph and requires identical reachability |

## Not covered

* Chapters 2-5 (not reachable from a fresh boot with this harness).
* Screens with an entry dialogue.
* A playthrough. Nothing here plays a seed to the end of a chapter.
