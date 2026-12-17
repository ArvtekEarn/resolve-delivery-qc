#!/usr/bin/env python3
"""Pre-delivery QC of a timeline: offline media, black gaps, flash frames, disabled clips, frame-rate
mismatches, leftover review markers, and (with ffmpeg) loudness of a rendered file.

Read-only. With --mark --apply it adds a marker at each problem (custom data 'rqc:...'), and
--clear-marks --apply removes only those markers.

  python delivery_qc.py check --timeline "EP12 final" --report qc.md
  python delivery_qc.py check --file ~/Deliveries/youtube/EP12.mp4 --target youtube
  python delivery_qc.py check --mark --apply
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_common as rc  # noqa: E402

TAG = "rqc"


def coverage_gaps(intervals, start, end):
    """Holes in the union of [a, b) intervals between start and end."""
    gaps, cur = [], start
    for a, b in sorted(intervals):
        if a > cur:
            gaps.append((cur, a))
        cur = max(cur, b)
    if cur < end:
        gaps.append((cur, end))
    return gaps


def check_timeline(resolve, project, tl, flash_frames=2, min_gap=1):
    fps = rc.timeline_fps(resolve, project, tl)
    t0, t1 = tl.GetStartFrame(), tl.GetEndFrame()
    issues = []

    def add(sev, kind, frame, msg):
        issues.append({"severity": sev, "kind": kind, "frame": int(frame),
                       "timecode": rc.frames_to_tc(int(frame), fps), "message": msg})

    video = []
    for idx, item in rc.track_items(tl, "video"):
        enabled_track = tl.GetIsTrackEnabled("video", idx)
        a, b = item.GetStart(), item.GetEnd()
        name = item.GetName()
        if not item.GetClipEnabled():
            add("warn", "disabled clip", a, f"V{idx} '{name}' is disabled (it renders as nothing)")
        elif enabled_track is not False:
            video.append((a, b))
        if b - a <= flash_frames:
            add("error", "flash frame", a, f"V{idx} '{name}' is only {int(b - a)} frame(s) long")
        mpi = item.GetMediaPoolItem()
        if mpi is not None:
            status = (mpi.GetClipProperty("Online Status") or "").strip()
            if status and status.lower() != "online":
                add("error", "offline media", a, f"V{idx} '{name}': media is {status} ({mpi.GetClipProperty('File Path')})")
            try:
                cfps = float(mpi.GetClipProperty("FPS") or 0)
            except (TypeError, ValueError):
                cfps = 0
            if cfps and abs(cfps - fps) > 0.01 and mpi.GetClipProperty("Type") not in ("Timeline", "Still", "Multicam"):
                add("info", "frame rate", a, f"V{idx} '{name}' is {cfps:g} fps in a {fps:g} fps timeline (retimed)")
    for a, b in coverage_gaps(video, t0, t1):
        if b - a >= min_gap:
            add("error", "black gap", a,
                f"{int(b - a)} frame(s) with no enabled video on any track")

    audio = []
    for idx, item in rc.track_items(tl, "audio"):
        a, b = item.GetStart(), item.GetEnd()
        if item.GetClipEnabled():
            audio.append((a, b))
        mpi = item.GetMediaPoolItem()
        if mpi is not None:
            status = (mpi.GetClipProperty("Online Status") or "").strip()
            if status and status.lower() != "online":
                add("error", "offline media", a, f"A{idx} '{item.GetName()}': media is {status}")
    if audio:
        for a, b in coverage_gaps(audio, t0, t1):
            if (b - a) / fps >= 0.5:
                add("warn", "audio hole", a, f"{(b - a) / fps:.1f} s with no audio on any track")

    for frame, m in sorted((tl.GetMarkers() or {}).items()):
        if (m.get("customData") or "").startswith(TAG + ":"):
            continue
        if m.get("color") in ("Red", "Yellow") or any(w in (m.get("note", "") + m.get("name", "")).lower()
                                                     for w in ("todo", "fix", "change", "check")):
            add("warn", "review marker", t0 + frame, f"{m.get('color')} marker '{m.get('name')}': {m.get('note', '')}")

    if tl.GetTrackCount("subtitle"):
        add("info", "subtitles", t0, f"{tl.GetTrackCount('subtitle')} subtitle track(s): check burn-in vs sidecar in the render settings")
    issues.sort(key=lambda i: (i["frame"], i["kind"]))
    return issues, {"fps": fps, "start": rc.frames_to_tc(t0, fps), "duration_s": round((t1 - t0) / fps, 2)}


def report_md(tl_name, meta, issues, loud=None):
    sev = {"error": 0, "warn": 0, "info": 0}
    for i in issues:
        sev[i["severity"]] += 1
    lines = [f"# Delivery QC: {tl_name}", "",
             f"{meta['duration_s']} s at {meta['fps']:g} fps, starts {meta['start']}. "
             f"**{sev['error']} errors, {sev['warn']} warnings, {sev['info']} notes.**", ""]
    if loud:
        lines += ["## Loudness of the rendered file", "", f"- File: `{loud['file']}`",
                  f"- Integrated {loud['integrated']:.1f} LUFS, LRA {loud.get('lra', float('nan')):.1f} LU, "
                  f"true peak {loud.get('true_peak', float('nan')):.1f} dBTP",
                  f"- Target {loud['target']}: " + ("PASS" if not loud["problems"] else "FAIL: " + "; ".join(loud["problems"])), ""]
    if issues:
        lines += ["| Timecode | Severity | Check | Detail |", "|---|---|---|---|"]
        lines += [f"| {i['timecode']} | {i['severity']} | {i['kind']} | {i['message']} |" for i in issues]
    else:
        lines.append("No timeline problems found.")
    lines += ["", "Not checked by this tool: picture content (black/frozen frames inside clips), "
              "audio phase and channel layout, captions text, legal/broadcast-safe levels."]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--timeline", help="default: the current timeline")
    c.add_argument("--flash-frames", type=int, default=2, help="clips this short or shorter are flagged (frames)")
    c.add_argument("--file", help="a rendered file to measure with ffmpeg")
    c.add_argument("--target", default="youtube", choices=sorted(rc.LOUDNESS_TARGETS))
    c.add_argument("--report", help="write a Markdown report here")
    c.add_argument("--json", action="store_true")
    c.add_argument("--mark", action="store_true", help="add a marker at each error/warning (needs --apply)")
    c.add_argument("--clear-marks", action="store_true", help="remove markers this tool added (needs --apply)")
    c.add_argument("--strict", action="store_true", help="exit 1 when there is any error")
    c.add_argument("--apply", action="store_true")
    m = sub.add_parser("measure", help="only measure a file's loudness (no Resolve needed)")
    m.add_argument("file"); m.add_argument("--target", default="youtube", choices=sorted(rc.LOUDNESS_TARGETS))
    args = ap.parse_args()

    if args.cmd == "measure":
        meas = rc.measure_loudness(args.file)
        probs = rc.judge_loudness(meas, args.target)
        print(json.dumps({**meas, "target": args.target, "problems": probs}, indent=2, ensure_ascii=False))
        return 1 if probs else 0

    resolve = rc.connect()
    pm, project, mp = rc.current(resolve)
    tl = rc.find_timeline(project, args.timeline)
    issues, meta = check_timeline(resolve, project, tl, args.flash_frames)
    loud = None
    if args.file:
        meas = rc.measure_loudness(args.file)
        loud = {"file": args.file, "target": args.target, **meas, "problems": rc.judge_loudness(meas, args.target)}
    text = report_md(tl.GetName(), meta, issues, loud)
    if args.json:
        print(json.dumps({"timeline": tl.GetName(), "meta": meta, "issues": issues, "loudness": loud}, indent=2))
    else:
        print(text)
    if args.report:
        with open(args.report, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")

    plan = rc.Plan("QC markers")
    t0 = tl.GetStartFrame()
    if args.clear_marks:
        ours = [mk["customData"] for mk in (tl.GetMarkers() or {}).values()
                if (mk.get("customData") or "").startswith(TAG + ":")]
        for cd in ours:
            plan.add(f"Remove QC marker {cd}", lambda cd=cd: tl.DeleteMarkerByCustomData(cd))
    if args.mark:
        existing = set((tl.GetMarkers() or {}).keys())
        for n, i in enumerate(issues, 1):
            if i["severity"] == "info":
                continue
            rel = i["frame"] - t0
            while rel in existing:
                rel += 1
            existing.add(rel)
            color = "Red" if i["severity"] == "error" else "Yellow"
            plan.add(f"{color} marker at {i['timecode']}: {i['kind']}",
                     lambda rel=rel, i=i, n=n, color=color: tl.AddMarker(rel, color, f"QC: {i['kind']}",
                                                                        i["message"], 1, f"{TAG}:{n}"))
    if plan.steps:
        print()
        rc.emit(plan, False)
        plan.execute(args.apply)
    errors = sum(1 for i in issues if i["severity"] == "error") + (1 if loud and loud["problems"] else 0)
    return 1 if (args.strict and errors) else 0


if __name__ == "__main__":
    sys.exit(rc.run_main(main))
