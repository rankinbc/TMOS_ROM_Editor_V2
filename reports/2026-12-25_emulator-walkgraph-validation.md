# Walk Graph vs. the Running Game — Emulator Validation

**Date:** 2026-12-25
**Purpose:** Check the model behind the `cohesive` randomizer against what the game engine actually does, on the original ROM and on randomized ROMs.
**ROM:** `TMOS_ORIGINAL.nes`, md5 `b3236db14c87f375e5f24a5b9b79f071`
**Emulator:** nes-py 9.0.1, driven from Python (frame stepping, controller input, RAM read/write)
**Scope:** all five chapters for the collision map and screen-edge crossings (sections 1-3); chapter 1 for free play, walking, jumping and doors (sections 4-6)
**Reproduce:** `python util/check-edges-emulator.py --rom ROM.nes --chapter all [--vanilla TMOS_ORIGINAL.nes]` reruns sections 1-3. Sections 4-6 were one-off scripts and are not in the repository.

---

## Method

The game is booted to the first playable screen (chapter 1, `0x63`). To put
the player on an arbitrary screen, the RAM copy of one of the current
screen's nav bytes (`$B4-$B7`) is overwritten and the player is walked off
that edge, so the target screen is loaded by the game's own transition code.
Writing the chapter number to `$82` at the same moment makes the engine load
the screen from that chapter's table, which is how chapters 2-5 are reached.
The player is then placed on a chosen cell by writing `$0602` / `$0603` /
`$0605`, input is held, and the result is read back from RAM (`$AB` screen,
`$0605` cell, `$0500-$05BF` live map).

Not testable this way: screens whose Event byte opens a dialogue on entry
(input freezes; 95 of 739) and 19 screens the nav-poke trick could not enter.
625 screens were tested.

---

## Results

### 1. Collision map

| Check | Result |
|-------|--------|
| Live map (`$0500`) equals the grid built from ROM, read right after entering (all chapters) | 625 of 625 screens |
| Chapter 1, entering each screen from all four sides | 130 of 131 screens identical; on the 131st (`0x4E`) a door had opened (section 6) |

### 2. Screen-edge crossings, original ROM

For each screen and each side with a neighbour: up to two exit cells whose
arrival cell is walkable and up to three whose arrival cell is solid.

| Chapter | Screens tested | Arrival walkable: neighbour loaded, player on the predicted cell | Arrival solid: transition happens, player placed in the solid cell |
|---------|----------------|------------------|----------------|
| 1 | 113 | 488 of 488 | 48 of 48 |
| 2 | 116 | 576 of 576 | 6 of 6 |
| 3 | 114 | 450 of 450 | 36 of 36 |
| 4 | 143 | 602 of 602 | 52 of 52 |
| 5 | 139 | 620 of 620 | 61 of 61 |
| **All** | **625** | **2,736 of 2,736** | **203 of 203** |

### 3. Screen-edge crossings, randomized ROM (seed 2026, default settings)

| Chapter | Arrival walkable: as predicted | Arrival solid: as predicted | Of those, over an edge the randomizer re-wired: new neighbour loaded, player on the predicted cell |
|---------|-------------------|----------------|----------------|
| 1 | 488 of 488 | 54 of 54 | 173 of 173 |
| 2 | 576 of 576 | 6 of 6 | 339 of 339 |
| 3 | 450 of 450 | 36 of 36 | 174 of 174 |
| 4 | 602 of 602 | 52 of 52 | 187 of 187 |
| 5 | 620 of 620 | 61 of 61 | 278 of 278 |
| **All** | **2,736 of 2,736** | **209 of 209** | **1,151 of 1,151** |

The live map equals the ROM grid on all 625 screens tested.

Reading the same ROM back from disk: 634 bytes differ from the original, 605
nav bytes and 29 shop prices. No other WorldScreen field changed, every shop
sells the items it sold before, and all five chapters have the original walk
signature with every node pinned.

An earlier randomized ROM (seed 7) gave the same picture in chapter 1:
488 of 488, 54 of 54, 173 of 173 re-wired.

#### Two things the first run got wrong (harness, not model)

| Symptom | Cause | Fix |
|---------|-------|-----|
| 4 "no transition" on chapter 2 screen `0x11` | the screen is its own left and up neighbour, so the screen number never changes; the player did wrap to the far side | a jump of the player's cell also counts as a crossing |
| 1 crossing from a top-right corner went right instead of up | a player in column 15 who last walked right crosses right on the next step whatever is pressed (14 of 14 holding Up, 11 of 11 holding Down; after last walking left: 12 of 12 go the way pressed) | each trial now enters the screen walking the way it is going to test |

The second one is engine behaviour and is recorded in
`knowledge/systems/collision.md`. Both crossings are ordinary edges of the
walk graph.

### 4. Free play

Four runs of 150,000 frames with a random bounce walker on the original ROM, chapter 1.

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

* Screens with an entry dialogue (95) and 19 the harness could not enter.
* Free play, walking into solids, jumping and doors in chapters 2-5.
* A playthrough. Nothing here plays a seed to the end of a chapter.
