# Collision, Movement and Screen-Edge Transitions

**Last Updated**: 2026-12-25
**Sources**: RETMOS disassembly (bank 4 `$825A`, `$8747`, `$81D2`; bank 5 `$A987`, `$AA1C`, `$AD65`, `$AE4E`; bank 7 `$EB03`), emulator measurements on the unmodified ROM (see [reports/2026-12-25_emulator-walkgraph-validation.md](../../reports/2026-12-25_emulator-walkgraph-validation.md))
**Confidence**: HIGH unless a row says otherwise

This is the authoritative description of what the player can stand on and how
they get from one screen to the next. The randomizer's walk graph
(`projects/TMOS_Randomizer_V2/src/tmos_randomizer/logic/walkgraph.py`) is a
direct implementation of it.

Related: [navigation.md](navigation.md) (nav bytes, stairways),
[../structures/worldscreen.md](../structures/worldscreen.md),
[../enums/tiles.md](../enums/tiles.md) (tile names).

---

## 1. The collision grid

A screen is **16 columns x 12 rows of 16 px cells**. Collision is decided per
cell, not per 32 px tile.

| Thing | Where | Notes | Confidence |
|-------|-------|-------|------------|
| Live map | RAM `$0500-$05BF` | one mini-tile id per cell, row-major, index = `row << 4 \| col` | HIGH |
| Mini-tile attribute table | bank 4 `$99FB`, file `0x11A0B`, 256 bytes | **high nibble = movement type** | HIGH |
| Tile table | bank 4 `$9AFB`, file `0x11B0B`, 4 bytes per tile | mini-tiles of a 32 px tile: TL, TR, BL, BR | HIGH |
| Lookup routine | bank 4 `$825A` | `LDA $0500,Y` -> `LDA $99FB,Y` -> `>> 4` | HIGH |

Building the grid from ROM (tiles -> mini-tiles -> attribute high nibble)
reproduces the live map exactly: on 130 of 131 chapter 1 screens the two were
identical in every cell, from every entry side. The one difference was a door
that had opened (section 5).

### Movement types

| Type | Meaning | Confidence |
|------|---------|------------|
| `$B` | Solid. The only type the walk check refuses. | HIGH |
| `$0`, `$1`, `$2`, `$4` | Plain ground. | HIGH |
| `$C` | Doorway (building doors, dungeon door arches). Passable. | HIGH |
| `$8`, `$9` | Stairway trigger cells. Passable. | HIGH |
| `$3`, `$5`, `$6`, `$7` | Special terrain (`$6` water, `$7` lava, ...). The collision check lets the player in; what happens next (damage, item needed) is not decoded. | MEDIUM |
| `$D`-`$F` | Returned as 0 by the walk check, i.e. passable. | MEDIUM |

4,716 attempts to walk from a walkable cell into a neighbouring `$B` cell,
across 115 chapter 1 screens: all refused.

---

## 2. Player position

| RAM | Meaning |
|-----|---------|
| `$0602` | player Y in pixels |
| `$0603` | player X in pixels |
| `$0605` | grid cell: **high nibble = row, low nibble = column** |
| `$0601` | state / facing |

A player standing on a cell is at `Y = row * 16 + 8`, `X = col * 16 + 8`.
While walking (1 px per frame) `$0605` keeps the last cell the player was
aligned on and changes when the pixel position reaches the next cell's
aligned value: walking left from column 2, it still reads column 2 at
X = 39 and reads column 1 at X = 24. RETMOS labels the routine at
bank 4 `$826B` "hi4 = Xcol lo4 = Yrow"; the code and the emulator both say
the opposite (see `_meta/conflicts.md`, CONFLICT-003).

The same packing is used by the WorldScreen `ExitPosition` byte.

---

## 3. Walking

Bank 5 `$A987` works out the cell ahead of the player from `$0605` and the
facing, refuses a cell that would leave the grid, and otherwise asks bank 4
jump-table entry 24 (`$8747`, reached through `$E074`) for its type. `$B`
blocks; everything else lets the step happen.

When the cell ahead is type 0 the routine also tests the second cell the
player overlaps sideways, which is why the player cannot clip a corner.

---

## 4. Jumping

Measured on the running game; the routine itself is not disassembled yet.

* A jump moves the player **exactly two cells** (32 px, 1 px per frame) in
  the facing direction.
* **Only the landing cell is tested.** The cell in between can be anything.
* If the landing cell is solid the player jumps on the spot.

| Cells ahead (1st, 2nd) | Walk | Jump | Trials |
|------------------------|------|------|--------|
| solid, plain | blocked | lands 2 cells on | 14 of 14 |
| solid, water (`$6`) | blocked | lands 2 cells on | 6 of 6 |
| solid, solid | blocked | blocked | 12 of 12 |
| solid edge cell, then off-screen | blocked | blocked | 14 of 14 |

Consequence: **a one-cell-thick obstacle does not separate two areas.** A
wall has to be two cells thick to hold the player back.

Confidence: HIGH for chapter 1 overworld and dungeon screens (emulator);
MEDIUM that no other chapter changes the rule. The randomizer does not rely
on it: its layouts are checked with and without jumps (`WalkModel.jumps`).

---

## 5. Doors that open

Dungeon rooms have a door arch in the top wall: doorway cells (`$C`) in row 1,
columns 6-9. In ROM the frame below it comes in two forms:

* **open** — rows 2-3 below the arch are walkable (e.g. Ch1 `0x4B`);
* **shut** — rows 2-3 are solid `$B` (e.g. Ch1 `0x4D`, `0x4E`).

A shut door opens at run time: about 150 frames after the player arrives
through it from the room above, cells (2,7) (2,8) become `$C` and (3,7) (3,8)
become type 0. Entering the room from any other side did not open it within
420 frames. What opens it for a player standing inside the room is **not
determined** (LOW: most likely clearing the room).

Mechanism: a ring buffer of (cell, mini-tile) pairs at `$03A2` (write index
`$03A0`, read index `$03A1`); bank 7 `$EB03` applies one pair per frame through
bank 4 jump-table entry 13 (`$81D2`), which writes `$0500,X` and redraws the
cell.

Consequence for static analysis: **the ROM grid understates what is
connected inside a screen.** Anything that reasons about reachability has to
tolerate extra passages inside a screen (the randomizer's default does; see
`docs/human/cohesive-randomizer.md`).

---

## 6. Walking off a screen edge

Bank 5 `$AD65` / `$AE4E`. Nav bytes are copied to RAM `$B4-$B7`
(right, left, down, up); the current screen is `$AB`, the previous one `$94`.

The player crosses **at the moment they would step into the outermost row or
column**, not after standing on it:

| Direction | Crosses when stepping into | Arrives at |
|-----------|----------------------------|------------|
| right | column 15 (X would reach 248) | column 0, same row |
| left | column 0 (X would reach 8) | column 15, same row |
| down | **row 11** (Y would reach 184) | **row 2**, same column |
| up | **row 1** (Y would reach 24) | **row 10**, same column |

Frame logs (chapter 1, screens `0x18` / `0x15`): walking down from row 10,
Y runs 168..183 and the next frame the player is on the lower screen at
Y = 40; walking right from column 13, X runs 216..247 and the next frame is
X = 8 on the right-hand screen; likewise left (X 40..9, then 248) and up
(Y 56..25, then 168).

Consequences:

* **Rows 1 and 11 are never stood on.** With a neighbour, stepping into them
  crosses; with `$FF` on that side the step is refused (walking up on `0x18`,
  which has no upper neighbour, stops at row 2). Nobody walks sideways along
  them. Row 0 is never entered either. The playfield is rows 2-10.
* **Columns 0 and 15 are stood on only after arriving there** from the
  neighbour. From there the player can walk up and down the column, step
  inward, or press outward to cross straight back.
* The step into the edge cell goes through the normal walk check, so the
  edge cell must not be solid. A jump from two cells in also crosses (seen once: Down + A from row 9).
* `$0605` holds the last cell the player was *aligned* on (it changes when
  the pixel position reaches `cell * 16 + 8`, in every direction).

`$FF` in a nav byte is a wall, `$FE` a building door.

On all 739 screens the edge rows and columns never join two interior areas
that are otherwise separate, and every walkable cell of columns 0 and 15 has
a walkable cell beside it or one further in. 138 walkable cells of rows 1
and 11 (47 screens) have solid cells behind them and cannot be reached from
inside, for example a doorway behind a shut door (section 5).

**The arrival cell is not tested for collision.** `$AE4E` adds the delta and
stores the new screen; if the neighbour has a wall where the player comes in,
the player is placed inside it. From there the normal walk check applies, so
they can step (or jump) to any walkable cell next to them.

| Check on the running game | Result |
|---------------------------|--------|
| Arrival cell walkable: landed on the predicted cell (all five chapters) | see the report; no mismatch |
| Arrival cell solid: transition happened anyway, player placed in the solid cell (all five chapters) | see the report; no mismatch |
| Transitions during 600,000 frames of random walking (chapter 1) that went to the nav-byte neighbour at the predicted cell | 1,313 of 1,317 (the other 4: two respawns after dying, two crossings made mid-jump, where `$0605` follows the jump arc) |

(Screens whose Event byte opens a dialogue on entry freeze input and were left
out of the automated checks.)

### Placing a player in column 15 by RAM write

A player *written* into column 15 after last walking right crosses to the
right on the next step, whatever direction is pressed (14 of 14 holding Up,
11 of 11 holding Down, and the same from rows 2 and 10); after last walking
left the same cells behave normally (12 of 12). This is the rule above seen
from an impossible state: walking right into column 15 always crosses, so the
engine never has a player standing there facing right. It matters to test
harnesses, not to play.

### Reaching other chapters in an emulator

`$82` holds the current chapter (0-based). Writing it just before a screen
transition makes the engine load the target screen from that chapter's table;
the live map then equals that chapter's ROM grid (512 of 512 screens checked in
chapters 2-5). Confidence: HIGH.

---

## 7. What is still unknown

| Question | Why it matters |
|----------|----------------|
| What opens a shut dungeon door from inside the room | static reachability inside dungeons |
| Effects of special terrain `$3 $5 $6 $7` | which item makes them safe |
| Blocking entities (NPCs, boulders) from the ObjectSet | they can stand on a path; in 1,904 side-to-side walks across screens (all chapters, plain ground) none closed a passage, but they are not decoded |
| Jumps, doors and free play in chapters 2-5 | edge crossings and the collision map were checked in all five chapters; the jump, door and random-walk experiments were run in chapter 1 only |
