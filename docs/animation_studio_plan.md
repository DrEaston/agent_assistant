# Animation studio: build clips from still frames (project "Dieter animation studio")

Today the lab (`/media/lab`, `core/mascot/`, `docs/mascot_plan.md`) plays whole clips that were made as GIF/WebP
and lines them up on one canvas. This plan adds the other way in: ChatGPT makes single **frames** (master pose with
only the eyes, mouth or head changed), and Dieter lines them up and strings them into clips himself.

**Intake:** answer 1, part of what exists. It extends the Media lab and `core/mascot/`; no new app, no new tile.

## What is already there, so it isn't rebuilt

- Auto-align: `core/mascot/frames.py` fits a picture's outline onto the shared 384 px canvas, bottom-centre on the
  paws, and scores how much two frames differ (seam score).
- Player, state machine and test scenarios on `/media/lab`; the clip list is `core/mascot/clips.json`.
- Media holds kept pictures; only kept ones can be used.

## What is new

1. **Frame library.** Kept Media pictures named like `sit_eyes-half.png` (see the project's rules for new frames)
   are listed on `/media/lab/frames`, grouped by pose (`sit`, `wake`) and by what changed (`eyes`, `mouth`, `head`).
   Each is auto-aligned to the master pose on load. A frame that doesn't line up (paws off, size off, background
   showing) is flagged with the numbers, and **Report this** files a Studio report naming the file, as the lab does.
2. **Clip editor.** Pick frames in order, give each a time (ms), choose once / loop / ping-pong, and play it right
   there at ¼, ½ or full speed with onion skin. Saving writes an entry to the clip list (a "frame clip" with its
   frame ids and times, not a GIF), using the same pose start/end fields so the state machine can use it.
   Presets: blink (open, half, closed, half, open, about 150 ms in all), talk (closed, slightly open, ah, oo).
3. **Transitions.** Between two frames (or two clips) with a seam score over the limit, the editor can add an
   in-between by cross-fading a chosen number of steps, and shows the new score. Nothing is saved over kept art.
4. **Export.** A saved clip downloads as a sprite sheet + timing file (what the player draws) and as an animated
   WebP, so it can go anywhere else Dieter needs him.
4b. **Player (built).** `core/ui/static/dieter-clip-player.js`: `DieterClip.load(id)` then `.play(canvas)` draws a saved clip from its timing file and sprite sheet.
5. **Put them in the app** (the project's later action): idle blink, kitchen wake-up and talking use the same player
   through the existing signals. Not part of this plan's first steps.

## Build order (one pull request each)

1. Frame library page: list kept frames, auto-align, flags, tests. Data: none new (reads Media).
2. Clip editor: preview only, nothing saved. Tests for timing and ordering.
3. Save clips: a new table in `core/mascot/store.py` (made on first use, additive), joined into the lab's clip list.
4. Transitions (cross-fade) with seam scores.
5. Export.

## Decisions for Curtis (waiting on his answer before steps 3 and 5)

- **Saved clips:** keep them in Dieter's data (edit on the phone, no deploy) or write them to `clips.json` through a
  pull request (slower; every change reviewed). Recommendation: Dieter's data.
- **Export:** is sprite sheet + animated WebP enough, or does he want MP4 / GIF too? Recommendation: WebP only.

Steps 1 and 2 need no decision: they add pages only for looking at frames and previewing, and save nothing.
