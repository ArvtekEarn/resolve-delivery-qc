---
name: resolve-delivery-qc
description: Runs a pre-delivery QC report on a DaVinci Resolve timeline (offline media, black gaps, flash frames, disabled clips, frame-rate mismatches, leftover review markers) and measures a rendered file's loudness and true peak against YouTube, EBU R128 or other targets. Use before exporting or sending a cut, or when the user asks to check a timeline or a render.
---

# Delivery QC (DaVinci Resolve Studio)

Read-only by default. Writes a Markdown report the user can keep or send.

## Workflow
1. Check the current timeline (or `--timeline NAME`):
   `python scripts/delivery_qc.py check --report qc.md`
2. To check a rendered file too (needs ffmpeg; no Resolve needed for `measure`):
   `python scripts/delivery_qc.py check --file ~/Deliveries/youtube/EP12.mp4 --target youtube`
   `python scripts/delivery_qc.py measure EP12_broadcast.mxf --target ebu-r128`
3. Summarise errors first (offline media, black gaps, flash frames, loudness), then warnings.
4. If the user wants to jump to each problem in Resolve, run a dry run with `--mark`, then
   `--mark --apply`: a red or yellow marker goes on each problem, tagged `rqc:`.
   `--clear-marks --apply` removes only those markers, never the user's own.

## What it checks
- Black gaps: frames where no enabled clip covers any video track.
- Flash frames: clips of 2 frames or fewer (`--flash-frames N`).
- Disabled clips, offline media (video and audio), clips at another frame rate.
- Red/yellow markers or markers saying todo/fix/change/check.
- Rendered file: integrated loudness, loudness range, true peak (ffmpeg ebur128). Targets:
  youtube -14 ±1, vimeo -16 ±1, podcast -16 ±1, ebu-r128 -23 ±0.5 (true peak -1 dBTP), atsc-a85 -24 ±2.

## Not checked
Picture content inside clips (black or frozen frames), audio phase and channel layout, caption
text, broadcast-safe video levels. Say so when the user asks for a full broadcast QC.

`--strict` exits with code 1 when there is any error (useful in a delivery checklist).
