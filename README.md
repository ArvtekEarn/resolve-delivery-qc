# resolve-delivery-qc

A free Claude skill that checks a DaVinci Resolve **Studio** timeline before you deliver it, and measures the
loudness of the rendered file.

[![tests](https://github.com/ArvtekEarn/resolve-delivery-qc/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ArvtekEarn/resolve-delivery-qc/actions/workflows/ci.yml)

> **Status:** built against Blackmagic's 21.1 API docs and type file; not yet run on a real Studio install by us.
> If you have Studio 21.1, a test report helps a lot: see [Testers wanted](#testers-wanted).

## What it checks

On the current timeline (or one you name):

| Check | Level |
|---|---|
| Offline media (video and audio) | error |
| Black gaps: frames where no enabled clip covers any video track | error |
| Flash frames: clips of 2 frames or fewer (`--flash-frames N`) | error |
| Disabled clips | warning |
| Audio holes: half a second or more with no audio on any track | warning |
| Leftover review markers: red or yellow, or saying todo / fix / change / check | warning |
| Clips at another frame rate than the timeline (retimed) | note |
| Subtitle tracks (reminder to check burn-in vs sidecar) | note |

On a rendered file (needs ffmpeg; works without Resolve): integrated loudness, loudness range and true peak
(ffmpeg `ebur128`), judged against a target:

| Target | Integrated | True peak max |
|---|---|---|
| `youtube` | -14 LUFS ±1 | -1 dBTP |
| `vimeo` | -16 LUFS ±1 | -1 dBTP |
| `podcast` | -16 LUFS ±1 | -1 dBTP |
| `ebu-r128` | -23 LUFS ±0.5 | -1 dBTP |
| `atsc-a85` | -24 LKFS ±2 | -2 dBTP |

It writes a Markdown report you can keep or send. It does **not** look at picture content inside clips (frozen or
black frames), audio phase or channel layout, caption text, or broadcast-safe levels.

## Safe by design

- **Read-only by default.** A normal run only reads the timeline.
- **Dry run first.** The only thing it can write is markers, so you can jump to each problem in Resolve:
  `--mark` shows what it would add; `--mark --apply` adds them, tagged `rqc:`. `--clear-marks --apply` removes
  only those markers, never your own.
- **Never deletes** clips, timelines, bins or render jobs. The tests fail if the script even mentions a delete call,
  and every test run fails if one is called on the fake Resolve.
- The script only calls methods listed in Blackmagic's scripting README or 21.1 type file (`api_surface.json`); a test
  enforces it.

## Install

**Needs:** DaVinci Resolve **Studio** (since 21.1, Python scripting is Studio-only), Preferences → System → General →
External scripting using = **Local**, Python 3.10+, and ffmpeg for loudness checks.

**Claude Code (plugin):**

```
/plugin marketplace add ArvtekEarn/arvtek-skills
/plugin install resolve-delivery-qc@arvtek-skills
```

**Any agent that reads SKILL.md** (Claude Code, Codex, Cursor and others, via the `skills` CLI):

```
npx skills add ArvtekEarn/resolve-delivery-qc
```

**By hand:** copy `skill/resolve-delivery-qc/` into `~/.claude/skills/` (or your project's `.claude/skills/`).

Then, with Resolve open on your project, ask Claude: *"QC my timeline before I export"* or *"check the loudness of
EP12.mp4 for YouTube"*.

## Run it yourself

```
python skill/resolve-delivery-qc/scripts/delivery_qc.py check --report qc.md
python skill/resolve-delivery-qc/scripts/delivery_qc.py check --file ~/Deliveries/EP12.mp4 --target youtube
python skill/resolve-delivery-qc/scripts/delivery_qc.py measure EP12_broadcast.mxf --target ebu-r128
```

`--strict` exits with code 1 on any error (useful in a delivery checklist); `--json` prints machine-readable output.

## Testers wanted

We don't have a Studio licence on our test machine, so the Resolve side has only run against a fake Resolve built
from Blackmagic's API docs. If you use **Resolve Studio 21.1**:

- **Try this QC skill** on a copy of a real project and tell us what it got right or wrong (the exact
  "Online Status" text Resolve gives for an offline clip, and whether markers land on the right frames, are the two
  things we most want to know).
- **Or test two more skills for free:** a **podcast multicam rough cut** that switches camera by speaker from
  Resolve's own speaker transcript, and **three captioned vertical Shorts** from a long video. Same dry-run-first,
  never-delete design. Testers keep them for good.

To take part, [open a "Real Resolve test report" issue](https://github.com/ArvtekEarn/resolve-delivery-qc/issues/new?template=real-resolve-test.yml):
your OS, Resolve version, the kind of footage, and what happened. Say there if you'd like the podcast or Shorts skill.

## Development

```
pip install pytest
python -m pytest
```

The tests run the script end to end against `tests/fake/DaVinciResolveScript.py`, an in-memory Resolve with a
20-minute interview timeline that has planted problems (a 12-frame gap, a flash frame, a disabled clip, offline
media, a red "fix" marker). ffmpeg tests measure a generated tone.

## License

MIT. Not affiliated with Blackmagic Design. DaVinci Resolve is a trademark of Blackmagic Design Pty Ltd.
