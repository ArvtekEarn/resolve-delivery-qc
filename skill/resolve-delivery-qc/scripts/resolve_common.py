"""Shared helpers for the Resolve Studio skill pack.

This file is copied into every skill's scripts/ folder by tools/sync_common.py, so each skill
installs on its own. Edit it here, then run the sync (a test checks the copies are identical).

Safety rules every script follows:
  * dry-run by default: the script prints a plan and changes nothing until you pass --apply;
  * it never deletes media, clips, bins, timelines or render jobs it did not create;
  * edits go to NEW timelines (a duplicate or a fresh one), never the timeline you were cutting;
  * 21.1-only calls are guarded by a version check and a clear message.
"""
from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field

# Calls a script of this pack must never make (checked in the tests too).
FORBIDDEN = {
    "MediaPool.DeleteClips", "MediaPool.DeleteFolders", "MediaPool.DeleteTimelines",
    "MediaPool.DeleteClipMattes", "Project.DeleteAllRenderJobs", "Timeline.DeleteClips",
    "Timeline.DeleteTrack", "Timeline.DeleteMarkersByColor", "MediaPoolItem.ReplaceClip",
    "MediaPoolItem.ClearTranscription", "Folder.ClearTranscription", "ProjectManager.DeleteProject",
    "TimelineItem.FlattenMulticam",
}


class ResolveError(RuntimeError):
    """A clear, user-facing failure (printed without a traceback)."""


# --------------------------------------------------------------------------- connection

def _add_module_path():
    """Make `import DaVinciResolveScript` work outside Resolve's console (paths from Blackmagic's README)."""
    api = os.environ.get("RESOLVE_SCRIPT_API")
    if not api:
        if sys.platform == "darwin":
            api = "/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting"
        elif sys.platform.startswith("win"):
            api = os.path.join(os.environ.get("PROGRAMDATA", r"C:\ProgramData"),
                               "Blackmagic Design", "DaVinci Resolve", "Support", "Developer", "Scripting")
        else:
            api = "/opt/resolve/Developer/Scripting"
    mod = os.path.join(api, "Modules")
    if os.path.isdir(mod) and mod not in sys.path:
        sys.path.append(mod)


def connect():
    """Return the `resolve` object. Works in Resolve's console (global `resolve`) or from a shell."""
    main = sys.modules.get("__main__")
    existing = getattr(main, "resolve", None)
    if existing is not None:
        return existing
    _add_module_path()
    try:
        import DaVinciResolveScript as dvr  # noqa: N813  (Blackmagic's module name)
    except ImportError as e:
        raise ResolveError(
            "Cannot import DaVinciResolveScript. Run this inside DaVinci Resolve Studio "
            "(Workspace > Console, or via the built-in AI assistant), or set RESOLVE_SCRIPT_API, "
            "RESOLVE_SCRIPT_LIB and PYTHONPATH as in Blackmagic's scripting README.") from e
    resolve = dvr.scriptapp("Resolve")
    if resolve is None:
        raise ResolveError("Resolve is not reachable. Is DaVinci Resolve Studio open, and is "
                           "Preferences > System > General > External scripting using set to Local?")
    return resolve


def version_tuple(resolve) -> tuple:
    try:
        v = resolve.GetVersion() or []
        return tuple(int(x) for x in v[:3] if isinstance(x, (int, float)) or str(x).isdigit())
    except Exception:  # pragma: no cover - very old builds
        return (0,)


def require(resolve, feature: str, minimum=(21, 1)):
    """Raise a clear error when a feature needs a newer Resolve.

    Note: Resolve's scripting objects are remote proxies; `hasattr` may say True for any name,
    so the version is the guard, not hasattr.
    """
    have = version_tuple(resolve)
    if have < tuple(minimum):
        raise ResolveError(f"{feature} needs DaVinci Resolve Studio {'.'.join(map(str, minimum))} or later; "
                           f"this is {'.'.join(map(str, have)) or 'unknown'}.")


def supports(resolve, minimum=(21, 1)) -> bool:
    return version_tuple(resolve) >= tuple(minimum)


def const(resolve, name: str):
    """Read a resolve.* enum constant (e.g. MULTICAM_ANGLE_SYNC_AUDIO); None if the build lacks it."""
    return getattr(resolve, name, None)


def current(resolve):
    pm = resolve.GetProjectManager()
    project = pm.GetCurrentProject() if pm else None
    if project is None:
        raise ResolveError("No project is open in Resolve.")
    return pm, project, project.GetMediaPool()


# --------------------------------------------------------------------------- settings (21.1 plural, older singular)

def project_setting(resolve, project, key):
    if supports(resolve):
        s = project.GetSettings() or {}
        return s.get(key)
    return project.GetSetting(key)


def timeline_setting(resolve, timeline, key):
    if supports(resolve):
        s = timeline.GetSettings() or {}
        return s.get(key)
    return timeline.GetSetting(key)


def set_timeline_settings(resolve, timeline, values: dict) -> bool:
    if supports(resolve):
        return bool(timeline.SetSettings(values))
    ok = True
    for k, v in values.items():
        ok = bool(timeline.SetSetting(k, v)) and ok
    return ok


def timeline_fps(resolve, project, timeline=None) -> float:
    raw = timeline_setting(resolve, timeline, "timelineFrameRate") if timeline else None
    raw = raw or project_setting(resolve, project, "timelineFrameRate") or 24
    try:
        return float(str(raw).split()[0])
    except ValueError:
        return 24.0


# --------------------------------------------------------------------------- timecode

def nominal(fps: float) -> int:
    return int(round(fps))


def is_drop_frame_rate(fps: float) -> bool:
    return abs(fps - 29.97) < 0.01 or abs(fps - 59.94) < 0.01


def tc_to_frames(tc: str, fps: float) -> int:
    """'HH:MM:SS:FF' (or ';' for drop-frame) -> frame count. Drop-frame handled for 29.97/59.94."""
    m = re.match(r"^(\d+):(\d+):(\d+)([:;.])(\d+)$", tc.strip())
    if not m:
        raise ValueError(f"bad timecode {tc!r}")
    h, mi, s, sep, f = int(m[1]), int(m[2]), int(m[3]), m[4], int(m[5])
    base = nominal(fps)
    frames = ((h * 60 + mi) * 60 + s) * base + f
    if sep == ";" and is_drop_frame_rate(fps):
        drop = 2 if base == 30 else 4
        total_min = h * 60 + mi
        frames -= drop * (total_min - total_min // 10)
    return frames


def frames_to_tc(frames: int, fps: float, drop: bool = False) -> str:
    base = nominal(fps)
    if drop and is_drop_frame_rate(fps):
        d = 2 if base == 30 else 4
        per10 = base * 600 - d * 9
        per1 = base * 60 - d
        tens, rem = divmod(frames, per10)
        if rem > d:
            frames += d * 9 * tens + d * ((rem - d) // per1)
        else:
            frames += d * 9 * tens
    f = frames % base
    s = frames // base
    sep = ";" if drop and is_drop_frame_rate(fps) else ":"
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}{sep}{f:02d}"


def seconds_to_frames(sec: float, fps: float) -> int:
    return int(round(sec * fps))


# --------------------------------------------------------------------------- media pool walking

def walk_folders(folder, path=""):
    """Yield (path, folder) for the folder and every sub-folder."""
    name = folder.GetName()
    here = f"{path}/{name}" if path else name
    yield here, folder
    for sub in folder.GetSubFolderList() or []:
        yield from walk_folders(sub, here)


def all_clips(media_pool):
    """Yield (bin path, MediaPoolItem) for every clip in the media pool."""
    for path, folder in walk_folders(media_pool.GetRootFolder()):
        for clip in folder.GetClipList() or []:
            yield path, clip


def find_clip(media_pool, name: str):
    hits = [c for _, c in all_clips(media_pool) if c.GetName() == name]
    if not hits:
        raise ResolveError(f"No clip named {name!r} in the media pool.")
    if len(hits) > 1:
        raise ResolveError(f"{len(hits)} clips are named {name!r}; rename one so the choice is unambiguous.")
    return hits[0]


def find_timeline(project, name: str | None):
    if not name:
        tl = project.GetCurrentTimeline()
        if tl is None:
            raise ResolveError("No timeline is open; open one or pass --timeline NAME.")
        return tl
    for i in range(1, (project.GetTimelineCount() or 0) + 1):
        tl = project.GetTimelineByIndex(i)
        if tl and tl.GetName() == name:
            return tl
    raise ResolveError(f"No timeline named {name!r}.")


def timeline_names(project) -> set:
    return {project.GetTimelineByIndex(i).GetName() for i in range(1, (project.GetTimelineCount() or 0) + 1)}


def unique_timeline_name(project, wanted: str) -> str:
    names, n, cand = timeline_names(project), 2, wanted
    while cand in names:
        cand = f"{wanted} ({n})"; n += 1
    return cand


def track_items(timeline, kind="video"):
    """Yield (track index, item) for every item on every track of the kind."""
    for idx in range(1, (timeline.GetTrackCount(kind) or 0) + 1):
        for item in timeline.GetItemListInTrack(kind, idx) or []:
            yield idx, item


# --------------------------------------------------------------------------- plan / apply

@dataclass
class Step:
    what: str                     # human sentence
    fn: object = None             # callable doing it (None = information only)
    detail: dict = field(default_factory=dict)


@dataclass
class Plan:
    title: str
    steps: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    data: dict = field(default_factory=dict)

    def add(self, what, fn=None, **detail):
        self.steps.append(Step(what, fn, detail))

    def warn(self, msg):
        self.warnings.append(msg)

    def render(self) -> str:
        out = [f"== {self.title} =="]
        for i, s in enumerate(self.steps, 1):
            out.append(f"{i:3d}. {s.what}")
        for w in self.warnings:
            out.append(f"  ! {w}")
        return "\n".join(out)

    def to_json(self) -> dict:
        return {"title": self.title, "steps": [{"what": s.what, **s.detail} for s in self.steps],
                "warnings": self.warnings, "data": self.data}

    def execute(self, apply: bool, log=print) -> list:
        """Run every step that has a function, in order. Stops at the first step that returns False/None."""
        if not apply:
            log("\nDRY RUN: nothing was changed. Re-run with --apply to do this.")
            return []
        results = []
        for i, s in enumerate(self.steps, 1):
            if s.fn is None:
                continue
            r = s.fn()
            results.append(r)
            if r is False or r is None:
                raise ResolveError(f"Step {i} failed in Resolve: {s.what}. Nothing after it was done; "
                                   "steps before it were (see above). Undo in Resolve with Cmd/Ctrl+Z if needed.")
            log(f"done {i}: {s.what}")
        return results


def emit(plan: Plan, as_json: bool, out_path: str | None = None):
    text = json.dumps(plan.to_json(), indent=2, default=str) if as_json else plan.render()
    print(text)
    if out_path:
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(plan.to_json(), fh, indent=2, default=str)


def run_main(main_fn):
    """Call main_fn(), print ResolveError messages cleanly, return an exit code."""
    try:
        return main_fn() or 0
    except ResolveError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2


def has_method(obj, name: str) -> bool:
    """Capability probe that does not trust hasattr (Resolve proxies can fabricate attributes)."""
    try:
        return name in dir(obj)
    except Exception:  # pragma: no cover
        return False


def check_studio(resolve):
    """Studio-only calls on the free edition open a modal that blocks later calls: check first."""
    try:
        name = resolve.GetProductName() or ""
    except Exception:  # pragma: no cover
        name = ""
    if name and "Studio" not in name:
        raise ResolveError("This needs DaVinci Resolve Studio (scripting and the AI features are Studio-only "
                           f"since 21.1); this is '{name}'.")


# --------------------------------------------------------------------------- loudness (ffmpeg, outside Resolve)

LOUDNESS_TARGETS = {
    # name: (integrated LUFS, tolerance LU, max true peak dBTP)
    "youtube": (-14.0, 1.0, -1.0),
    "vimeo": (-16.0, 1.0, -1.0),
    "ebu-r128": (-23.0, 0.5, -1.0),
    "atsc-a85": (-24.0, 2.0, -2.0),
    "podcast": (-16.0, 1.0, -1.0),
}


def parse_ebur128(stderr: str) -> dict:
    """Parse the Summary block that `ffmpeg -af ebur128=peak=true` prints."""
    out = {}
    summary = stderr.rsplit("Summary:", 1)[-1]
    for key, pat in (("integrated", r"I:\s+(-?[\d.]+|-inf)\s+LUFS"), ("lra", r"LRA:\s+(-?[\d.]+)\s+LU"),
                     ("true_peak", r"Peak:\s+(-?[\d.]+|-inf)\s+dBFS")):
        m = re.search(pat, summary)
        if m:
            out[key] = float(m.group(1)) if m.group(1) != "-inf" else float("-inf")
    return out


def measure_loudness(path: str) -> dict:
    """Integrated loudness, LRA and true peak of a rendered file, measured with ffmpeg's ebur128 filter."""
    import shutil, subprocess
    ff = shutil.which("ffmpeg")
    if not ff:
        raise ResolveError("ffmpeg is not installed, so loudness can't be measured (Resolve's API has no "
                           "loudness meter). Install ffmpeg or check loudness on the Fairlight page.")
    if not os.path.exists(path):
        raise ResolveError(f"No file at {path}.")
    p = subprocess.run([ff, "-hide_banner", "-nostats", "-i", path, "-af", "ebur128=peak=true", "-f", "null", "-"],
                       capture_output=True, text=True)
    res = parse_ebur128(p.stderr)
    if "integrated" not in res:
        raise ResolveError(f"ffmpeg could not measure {path} (no audio stream?).")
    return res


def judge_loudness(meas: dict, target: str) -> list:
    """Return a list of problems (empty = pass) for a measurement against a named target."""
    lufs, tol, tp = LOUDNESS_TARGETS[target]
    probs = []
    if abs(meas["integrated"] - lufs) > tol:
        probs.append(f"integrated loudness {meas['integrated']:.1f} LUFS, target {lufs:.0f} ±{tol} LU")
    if meas.get("true_peak", -99) > tp:
        probs.append(f"true peak {meas['true_peak']:.1f} dBTP, max {tp:.0f}")
    return probs


# --------------------------------------------------------------------------- transcripts

SILENCE = "(...)"


def clip_fps(clip) -> float:
    try:
        return float(clip.GetClipProperty("FPS") or 24)
    except (TypeError, ValueError):
        return 24.0


def clip_start_seconds(clip) -> float:
    fps = clip_fps(clip)
    tc = clip.GetClipProperty("Start TC") or "00:00:00:00"
    return tc_to_frames(tc, fps) / fps


def clip_seconds(clip) -> float:
    fps = clip_fps(clip)
    try:
        return int(clip.GetClipProperty("Frames")) / fps
    except (TypeError, ValueError):
        return 0.0


def _seg_seconds(tc: str, fps: float, start_s: float) -> float:
    """Transcript timecodes are source timecodes (e.g. '01:00:02:05'); fall back to clip-relative."""
    t = tc_to_frames(tc, fps) / fps
    return t - start_s if t >= start_s - 1e-6 else t


def parse_srt(text: str) -> list:
    segs = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = [l for l in block.strip().splitlines() if l.strip()]
        for i, l in enumerate(lines):
            m = re.match(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)", l)
            if m:
                g = [int(x) for x in m.groups()]
                s = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000
                e = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000
                body = " ".join(lines[i + 1:])
                spk = None
                sm = re.match(r"^\[?([A-Za-z][\w .'-]{0,30}?)\]?:\s+(.*)$", body)
                if sm:
                    spk, body = sm.group(1), sm.group(2)
                segs.append({"start": s, "end": e, "text": body, "speaker": spk, "silence": False})
                break
    return segs


def load_transcript(resolve, clip, path: str | None = None) -> list:
    """Segments as [{start, end (seconds from clip start), text, speaker, silence}].

    From a file (.srt, or .json in GetTranscription's shape) when given, else from Resolve's own
    transcription (MediaPoolItem.GetTranscription, 21.1+). Returns [] when the clip isn't transcribed.
    """
    fps, start_s = clip_fps(clip), clip_start_seconds(clip)
    if path:
        raw = open(path, encoding="utf-8").read()
        if path.lower().endswith(".srt"):
            return parse_srt(raw)
        data = json.loads(raw)
    else:
        require(resolve, "Reading Resolve's transcript (MediaPoolItem.GetTranscription)")
        data = clip.GetTranscription() or {}
    segs = []
    for s in data.get("segments", []) or []:
        text = (s.get("text") or "").strip()
        a, b = _seg_seconds(s["start"], fps, start_s), _seg_seconds(s["end"], fps, start_s)
        if b <= a:
            continue
        segs.append({"start": a, "end": b, "text": text, "speaker": s.get("speaker"),
                     "silence": text == SILENCE or text == ""})
    segs.sort(key=lambda x: x["start"])
    return segs


def fmt_s(sec: float) -> str:
    m, s = divmod(max(sec, 0.0), 60)
    return f"{int(m // 60):02d}:{int(m % 60):02d}:{s:05.2f}"
