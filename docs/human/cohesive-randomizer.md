# The Cohesive Randomizer

The default map strategy (`strategy: "cohesive"`). It shuffles where screens
sit on the map and guarantees two things about every ROM it writes:

* **Finishable** — everything you could reach in the original game you can
  still reach, in the same order, through the same doors, stairways and
  gates.
* **Cohesive** — the map still looks like one made by hand: paths meet
  paths, walls meet walls, and a screen only ever appears among screens of
  its own kind.

If a layout cannot be shown to meet both, it is thrown away. A ROM is only
written when every chapter passed.

---

## What it changes

Only the four navigation bytes of each screen (which screen lies to the
right, left, below and above). A screen's tiles, enemies, objects, shop,
event and palette are never touched, and a screen keeps its number, so
stairways, time doors and everything else that names a screen by number
still point at the right place.

Think of the map as a jigsaw: the pieces are lifted and put back in
different places, but only where they fit.

With the default configuration the only other change in the ROM is shop
prices (each within 25% of the original). Every shop sells what it sold
before.

## How "finishable" is established

1. **The same collision data the game uses.** Each screen is turned into a
   16 x 12 grid of cells using the engine's own tables (see
   `knowledge/systems/collision.md`), not a hand-made list of walkable
   tiles.
2. **A walk graph.** Each walled-off part of a screen is a node; walking off
   a screen edge, taking a stairway or a warp is an edge. Areas the player
   can roam freely in both directions form a *zone*. Screens with a story
   event (a gate, a boss, a scripted encounter) are never moved and always
   separate zones. A stairway, or a hidden building that appears when the
   Oprin magic is used, does not count: those screens are ordinary pieces
   and take their stairway or building with them.
3. **The rule.** After the shuffle, every part of every screen must be in
   the same zone as before, and the links between zones must be the same.
   When that holds, any route that existed in the original exists in the
   shuffled game and no new shortcut around a gate has appeared.
4. **Under every reading of the rules.** Some things about the engine are
   not fully decoded (which special terrain needs an item) and some were
   modelled more than one way to be safe (what a player can do after
   crossing into a neighbour's wall; whether the top and bottom rows can be
   stood on; whether a one-cell obstacle can be jumped). The rule is checked
   under all 96 combinations and must hold in every one.
5. **Checked from scratch.** The finished layout is re-analysed from the
   ROM data and compared with the original. The search that produced it is
   not trusted.

Because every part of every screen stays in its zone, the result also holds
for anything the grid cannot show *inside* a screen: a dungeon door that
opens when the room is cleared, a hidden passage, a jump over a rock. Those
travel with the screen and connect the same zones as before.

## How "cohesive" is established

A screen may only move to a position where:

* its edges line up with the new neighbours cell for cell (open against
  open, wall against wall), or the join is exactly as untidy as the original
  join at that spot;
* a side with no neighbour (map edge) gets a screen that is closed on that
  side, or was at a map edge on that side originally;
* building doors are on the same sides;
* it has the same look (area type and palette);
* it stays on the same contiguous map (overworld, a town, a palace floor…)
  and in the same era (present or past).

## Checked on the real game

The model was compared with the running game in an emulator, in all five
chapters (`reports/2026-12-25_emulator-walkgraph-validation.md`):

* the engine's live collision map equals the one built from ROM;
* every screen-edge crossing tested lands on the predicted cell, on the
  original ROM and on a shuffled ROM, including every re-wired edge tested;
* walking into a solid cell is always refused (chapter 1);
* every path the model says is open across a screen could be walked in the
  game (1,904 side-to-side walks on the original ROM and again on a
  shuffled one, 860 of those leaving over a re-wired edge), going around
  the objects and enemies in the way;
* 400,000 frames of random play on a shuffled ROM produced no unexpected
  screen transition.

## How much moves, and how much it varies

With the default settings **179 of 739 screens (24%)** change place, in
every seed. The original map is a tight jigsaw: most screens have edges no
other screen of the same look shares, and those can only stay where they
are.

The same 179 positions change in every seed; what differs is which screen
ends up in each. Measured over 24 seeds:

| Chapter | Positions that change | Different screens seen per position | Distinct layouts in 24 seeds |
|---------|-----------------------|-------------------------------------|------------------------------|
| 1 | 21 | 1.4 on average, at most 2 | 8 |
| 2 | 59 | 3.0 on average, at most 8 | 24 |
| 3 | 34 | 1.4 on average, at most 2 | 14 |
| 4 | 29 | 1.6 on average, at most 3 | 15 |
| 5 | 36 | 1.8 on average, at most 5 | 23 |

So this is a careful shuffle, not a new world: the overall shape of each
chapter stays, and about a quarter of the screens (with whatever is on
them: towns, shops, caves, enemies) turn up somewhere else. Chapters 1 and
3 have few possible layouts. More variety needs `seam_tolerance` above 0
(see below) or a strategy that edits screens, which this one deliberately
does not do.

## Settings (`config/default.yaml`, section `cohesive`)

| Setting | Default | Effect | Screens moved |
|---------|---------|--------|---------------|
| `seam_tolerance` | `0` | How many cells of a new join may fail to line up. Raises variety, costs looks. Never affects finishability. | `4` -> about 225 * |
| `match_look` | `true` | Only swap screens with the same area type and palette. | `false` -> about 187 * |
| `cross_zone` | `false` | Let plain scenery screens change area. Relies on the collision model being complete for those screens, so it is off by default. | `true` -> about 186 * |
| `method` | `search` | `exact` only swaps screens whose edges are identical. | `exact` -> fewer |
| `intensity` | `1.0` | Share of candidates that are shuffled. | scales down |

\* Measured before the last two model readings were added (when the default
moved 180); expect a screen or two fewer now.

## Limits

* **No full playthrough has been done.** The guarantee is "equivalent to
  the original game's map", established by analysis and by emulator checks
  of the mechanics, not by playing a seed to the credits.
* The emulator checks cover the collision map, edge crossings, walking
  through screens and free play in all five chapters; jumps and doors were
  checked in chapter 1 only. 20 screens could not be entered by the test
  harness.
* Objects and enemies that stand in the way are not in the model. None was
  found that closes a passage (see above), but passages over special
  terrain (water and the like) were not walked.
* Other features (shops, enemies, stats) are separate from this strategy.
  Shuffling items between shops is off by default because nothing checks
  that each chapter still sells what it needs.

## Running it

```bash
tmos-randomize randomize TMOS_ORIGINAL.nes out.nes --seed 1234
```

The command prints two numbers: "Screens moved" (screens that sit in a new
place, 179 at the defaults) and "Modified screens" (every screen whose
neighbours changed, about 320). The spoiler log lists, per chapter, which
screens moved and that the layout was verified.
