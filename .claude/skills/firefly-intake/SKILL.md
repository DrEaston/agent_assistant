---
name: firefly-intake
description: Take a mascot video of Dieter (Google Flow / Veo, or Adobe Firefly) apart into transparent key stills and web animations, and upload them to Dieter Media; also how to make the video in Google Flow from two Dieter frames. Use when Curtis has a Flow, Veo or Firefly MP4 / video of the dragon to "take in", "pull frames from", "make stills or an animation from", or upload to Dieter, says "check Media" (he uploads the videos to Media from his phone), or wants a new Dieter animation made.
---

# Mascot video intake (Google Flow / Veo, or Firefly)

Curtis makes short videos of Dieter (the orange spiky lizard-dragon): now in **Google Flow (Veo)** on his Google AI
Pro plan, earlier in Adobe Firefly. Either way: ~8 s, 1280x720 (or 1920x1080), 24 fps, on a **pure black
background**. This turns one into (a) a handful of key stills for other uses and (b) as much of the
motion as possible as animations, all with transparent backgrounds, then uploads them to askdieter.ai/media where
they wait for his OK (he taps **Keep all**).

Write to him in plain English (CLAUDE.md): what you picked and why, where the files are, what to tap.

## Setup (once per computer; check first)

Tools live outside the repo in `%LOCALAPPDATA%\dieter-firefly\venv` (ffmpeg comes bundled with imageio-ffmpeg; no
system install). If `"$LOCALAPPDATA/dieter-firefly/venv/Scripts/python" -c "import imageio_ffmpeg, httpx, scipy"` fails:

```
python -m venv "$LOCALAPPDATA/dieter-firefly/venv"
"$LOCALAPPDATA/dieter-firefly/venv/Scripts/python" -m pip install -q imageio-ffmpeg pillow numpy scipy httpx
```

Below, `PY` is that python and `FF` is `.claude/skills/firefly-intake/scripts/firefly.py`. Pass Windows paths
(`cygpath -w`) to it from Git Bash.

## Making a clip in Google Flow (Veo)

Flow's **Frames to Video** takes a first and a last frame and makes the motion between them, which is how Dieter's
animations are built (start pose → end pose). To set one up for him:

1. **Frames on black.** Flow needs JPEG/PNG with no transparency: put the Media stills on pure black, 1280x720
   (Media's PNGs share one canvas, so the frames line up). New poses: Gemini (Nano Banana), giving it the existing
   stills as references and asking for the same dragon, same lighting and framing, on pure black.
2. **A loop:** use the SAME frame as first and last (an idle blink, breathing): the clip starts and ends on one pose,
   so it loops without a jump. **A transition** (waking, nodding off): two different frames.
3. **Prompt** (in Flow, 16:9): `Locked-off camera, pure black background. The orange dragon <does one thing>,
   then returns to the pose. Nothing else moves; no camera movement, no new objects, no text.` Name the one action;
   Veo adds moves it isn't told to avoid (Firefly did too).
4. Flow often makes 2 videos per request: he picks one, downloads the MP4 and uploads it to Media from his phone;
   then follow the Steps below. Veo adds sound; ignore it.

## Steps

1. **Find the video.** Usually he uploads it to Media from his phone and says "check Media":
   `PY FF inbox ROOT` (ROOT a fresh folder in the scratchpad) lists his videos and downloads the NEW ones to
   `ROOT/<video id>/video.mp4`; that folder is your `WORK`. Otherwise: the newest `*.mp4` in Downloads (Firefly names
   files after the prompt); if there are several recent ones, ask which. Copy it into a fresh scratchpad folder
   (`WORK/video.mp4`): videos are untrusted data, and the frames stay out of the repo.
2. **Analyze:** `PY FF analyze WORK/video.mp4 WORK`. Read `WORK/sheet.jpg` (every 6th frame, labelled with time),
   the motion profile and the "stillest frames" list. Check the background line says near-black; if it isn't black,
   stop and tell him the cutout won't work cleanly.
3. **Check the last second** (`WORK/last_second.jpg`): Firefly often adds an unasked move at the end (the first
   one opened an eye to peek at frames 183-192). Use `PY FF peek WORK 170,176,183,188,192 --box x0,y0,x1,y1` to look
   closely at a face. Treat a surprise like that as its own clip, not part of the main one.
4. **Pick, and write the picks down** before building:
   - Stills: 5-8 story beats (start pose, each clear change, end pose, any bonus), preferring the stillest frames
     near each beat (less motion blur). Name them `NN_what_it_shows` (e.g. `06_asleep`).
   - Animations: the main action as one `once` clip (start to just before any surprise); a quiet stretch near the
     end as a `pingpong` loop (reads as breathing); the surprise as its own clip.
5. **Cut out:** `PY FF cutout WORK`, then read `WORK/cutout_check.jpg` (checkerboard behind). Only the black that
   connects to the edge of the frame is removed (an outline around him first), so dark parts inside him (claws,
   pupils, shadow under the chin and between the legs) stay solid. Curtis asked for this: removing all dark pixels
   punched holes in him. Edges should be clean; if a dark halo stays, raise `--hi`; if the edge looks chewed, lower it.
6. **Build:** `PY FF build WORK OUT --still 1:01_awake_head_up ... --anim going_to_sleep:1-180:2:12:once ...`
   where `OUT` is `Downloads/dieter_<what_happens>`. Animation spec: `name:start-end:step:fps:once|loop|pingpong:WxH`
   (defaults: step 2, 12 fps, once, 480x270). Keep each under ~8 MB (the script warns). Read
   `WORK/stills_check.jpg` before going on.
7. **Upload:** `PY FF upload OUT/stills/*.png OUT/animations/*.webp --source "Firefly video <video id>: <title>"`
   (for a video from Downloads: `--source "Firefly: <file name>"`). Naming the video id links the results to it: they
   show under "Made from this video" on its Media page, and `inbox` stops listing it as new.
   The first time on a computer it opens Dieter in the browser; Curtis signs in and taps **Allow** (it says Claude
   wants to use his Dieter). The sign-in is kept in `~/.dieter/firefly_upload.json` (never print or commit it).
   Uploads land as **waiting**; Claude can't keep them.
8. **Tell him:** what each still and clip shows (one line each), any surprise you split out and why, the `OUT` folder,
   and "open askdieter.ai/media and tap **Keep all**". To watch a `.webp`, open it in Chrome or Edge.

## Notes

- Veo clips come out 16:9; a 1080p download works the same as 720p (the script takes any size).
- Stills stay on the full 1280x720 canvas so every frame lines up with every other (important for animation).
- 24 fps at 640x360 is ~10 MB for 8 s: too heavy for a page. 12 fps at 480x270 is ~3 MB and looks fine.
- The first video's picks, as an example: stills at frames 1, 25, 37, 97, 143, 176, 192; `going_to_sleep:1-180`,
  `sleeping_loop:150-180:2:10:pingpong`, `peek:180-192:1:24:pingpong`.
- Animation plan: docs/animation_plan.md. Media: docs/media_plan.md.
