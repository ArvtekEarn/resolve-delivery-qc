"""Test fixtures: a fake Resolve project with planted problems and a helper that runs the QC script end to end."""
from __future__ import annotations

import contextlib
import io
import os
import runpy
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests", "fake"))
import DaVinciResolveScript as fake  # noqa: E402

SKILLS = os.path.join(ROOT, "skill")
FORBIDDEN = {
    "MediaPool.DeleteClips", "MediaPool.DeleteFolders", "MediaPool.DeleteTimelines",
    "MediaPool.DeleteClipMattes", "Project.DeleteAllRenderJobs", "Timeline.DeleteClips",
    "Timeline.DeleteTrack", "Timeline.DeleteMarkersByColor", "MediaPoolItem.ReplaceClip",
    "MediaPoolItem.ClearTranscription", "Folder.ClearTranscription", "ProjectManager.DeleteProject",
    "TimelineItem.FlattenMulticam",
}
MUTATING = {"MediaPool.CreateEmptyTimeline", "MediaPool.AppendToTimeline", "MediaPool.MoveClips",
            "MediaPool.AddSubFolder", "MediaPool.CreateMulticamClip", "Timeline.DuplicateTimeline",
            "Timeline.NormalizeAudioLevel", "Timeline.SetSettings", "Timeline.SetSetting", "Timeline.AddMarker",
            "Timeline.DeleteMarkerByCustomData", "Timeline.CreateSubtitlesFromAudio", "Timeline.SetName",
            "TimelineItem.SetProperties", "TimelineItem.SetProperty", "TimelineItem.PerformMulticamSmartSwitch",
            "Project.AddRenderJob", "Project.SetRenderSettings", "Project.StartRendering",
            "Project.SetCurrentRenderFormatAndCodec", "Project.LoadRenderPreset", "MediaPoolItem.TranscribeAudio",
            "Folder.Export", "MediaPool.ExportMetadata", "Project.SetCurrentTimeline", "Project.SetCurrentRenderMode"}

SCRIPTS = {
    "qc": os.path.join(SKILLS, "resolve-delivery-qc", "scripts", "delivery_qc.py"),
}


def tc(sec, fps, base_h=0):
    f = int(round(sec * fps))
    n = int(round(fps))
    s = f // n
    return f"{base_h + s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}:{f % n:02d}"


# ------------------------------------------------------------------ scenario 2: 20-min single camera

def single_transcript(fps=24.0, minutes=20):
    words = ["the", "point", "is", "that", "nobody", "measures", "this", "properly", "and", "it", "costs",
             "money", "every", "single", "day", "why", "because", "teams", "guess"]
    segs, t, i = [], 0.0, 0
    while t < minutes * 60 - 12:
        if i % 9 == 4:
            d, text = 2.5, "(...)"
        else:
            d = 6 + (i * 7) % 7
            n = 8 + (i * 5) % 20
            text = " ".join(words[(i + k) % len(words)] for k in range(n))
            if i % 13 == 0:
                text += " Why does nobody fix this? Because 90 percent never measure it!"
        segs.append({"start": tc(t, fps, 1), "end": tc(t + d, fps, 1), "text": text, "speaker": None,
                     "words": []})
        t += d; i += 1
    return {"language": "en", "segments": segs}


def make_single(version=(21, 1, 0, 14)):
    fake.reset(version)
    fps = 24.0
    p = fake.Project("Interview 20min", fps=fps)
    clip = fake.MediaPoolItem("Interview.mov", {"FPS": fps, "Frames": str(20 * 60 * 24), "Start TC": "01:00:00:00",
                                                "Resolution": "3840x2160", "Usage": "6"},
                              transcription=single_transcript(fps))
    music = fake.MediaPoolItem("Music.wav", {"Type": "Audio", "FPS": fps, "Usage": "1", "Frames": "14400"}, kind="Audio")
    off = fake.MediaPoolItem("Cutaway.mov", {"Online Status": "Offline", "Usage": "1", "FPS": 25.0})
    p.media_pool.root.clips += [clip, music, off]
    tl = fake.Timeline("Main edit", fps, project=p)
    s0 = tl.GetStartFrame()
    # V1: cut1 0-2400, gap 12 frames, cut2 2412-4800, flash 1 frame, cut3 4801-7200 (disabled), cut4 7200-9600
    v = [(0, 2400, clip, True), (2412, 4800, clip, True), (4800, 4801, clip, True),
         (4801, 7200, clip, False), (7200, 9600, off, True)]
    for a, b, mpi, en in v:
        tl.add("video", 1, fake.TimelineItem(mpi.name, s0 + a, s0 + b, mpi, "video", en))
        tl.add("audio", 1, fake.TimelineItem(mpi.name, s0 + a, s0 + b, mpi, "audio", True))
    tl.add("audio", 2, fake.TimelineItem("Music.wav", s0, s0 + 9600, music, "audio"))
    tl.markers[100] = {"color": "Red", "name": "fix", "note": "fix colour on this shot", "duration": 1, "customData": ""}
    tl.markers[200] = {"color": "Blue", "name": "chapter", "note": "Intro", "duration": 1, "customData": ""}
    p.timelines.append(tl); p.current_timeline = tl
    return fake.install(p), p


# ------------------------------------------------------------------ helpers

@contextlib.contextmanager
def _argv(args):
    old = sys.argv
    sys.argv = list(args)
    try:
        yield
    finally:
        sys.argv = old


def run(script, *args):
    """Run a skill script as __main__; return (exit code, stdout+stderr)."""
    path = SCRIPTS[script]
    buf = io.StringIO()
    code = 0
    with _argv([path, *args]), contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            runpy.run_path(path, run_name="__main__")
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    return code, buf.getvalue()


def names(calls=None):
    return [c[0] for c in (calls if calls is not None else fake.CALLS)]


@pytest.fixture(autouse=True)
def never_forbidden():
    fake.CALLS.clear()
    yield
    bad = [n for n in names() if n in FORBIDDEN]
    assert not bad, f"forbidden calls made: {bad}"


@pytest.fixture
def single():
    return make_single()
