import json
import os
import re
import shutil
import subprocess
import sys

import pytest

from conftest import MUTATING, ROOT, SCRIPTS, fake, make_single, names, run

sys.path.insert(0, os.path.join(ROOT, "skill", "resolve-delivery-qc", "scripts"))
import resolve_common as rc  # noqa: E402


# ---------------------------------------------------------------- delivery QC

def test_qc_finds_the_planted_problems(single):
    code, out = run("qc", "check", "--json")
    assert code == 0
    data = json.loads(out)
    kinds = [(i["kind"], i["timecode"]) for i in data["issues"]]
    assert ("black gap", "01:01:40:00") in kinds                  # 12-frame hole after cut 1
    assert ("flash frame", "01:03:20:00") in kinds                # 1-frame clip
    assert ("disabled clip", "01:03:20:01") in kinds
    assert ("offline media", "01:05:00:00") in kinds
    assert ("review marker", "01:00:04:04") in kinds              # red 'fix colour' marker
    assert not any(k == "review marker" and "chapter" in i["message"] for i in data["issues"] for k in [i["kind"]])
    gap = next(i for i in data["issues"] if i["kind"] == "black gap" and i["timecode"] == "01:01:40:00")
    assert "12 frame" in gap["message"]
    assert not (set(names()) & MUTATING)


def test_qc_clean_timeline_passes():
    _, project = make_single()
    tl = project.timelines[0]
    clip = tl.tracks["video"][0][0].mpi
    s0 = tl.GetStartFrame()
    tl.tracks = {"video": [[fake.TimelineItem("a", s0, s0 + 2400, clip)]],
                 "audio": [[fake.TimelineItem("a", s0, s0 + 2400, clip, "audio")]], "subtitle": []}
    tl.markers = {}
    code, out = run("qc", "check", "--strict")
    assert code == 0 and "0 errors, 0 warnings" in out


def test_qc_strict_exit_and_report(single, tmp_path):
    rep = tmp_path / "qc.md"
    code, out = run("qc", "check", "--strict", "--report", str(rep))
    assert code == 1
    assert rep.read_text().startswith("# Delivery QC: Main edit")


def test_qc_markers_added_and_cleared_without_touching_user_markers(single):
    _, project = single
    tl = project.timelines[0]
    code, out = run("qc", "check", "--mark")
    assert "DRY RUN" in out and "Timeline.AddMarker" not in names()
    run("qc", "check", "--mark", "--apply")
    ours = [m for m in tl.markers.values() if m["customData"].startswith("rqc:")]
    assert len(ours) >= 5
    assert tl.markers[100]["name"] == "fix" and tl.markers[200]["name"] == "chapter"
    run("qc", "check", "--clear-marks", "--apply")
    assert not [m for m in tl.markers.values() if m["customData"].startswith("rqc:")]
    assert set(tl.markers) == {100, 200}


def test_parse_ebur128_summary():
    sample = """[Parsed_ebur128_0 @ 0x1] Summary:

  Integrated loudness:
    I:         -14.2 LUFS
    Threshold: -24.4 LUFS

  Loudness range:
    LRA:         5.1 LU
    Threshold: -34.3 LUFS
    LRA low:   -18.0 LUFS
    LRA high:  -12.9 LUFS

  True peak:
    Peak:       -1.4 dBFS"""
    m = rc.parse_ebur128(sample)
    assert m == {"integrated": -14.2, "lra": 5.1, "true_peak": -1.4}
    assert rc.judge_loudness(m, "youtube") == []
    probs = rc.judge_loudness(m, "ebu-r128")
    assert len(probs) == 1 and "-23" in probs[0]
    assert rc.judge_loudness({**m, "true_peak": -0.4}, "youtube") == ["true peak -0.4 dBTP, max -1"]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_measure_real_file(tmp_path):
    f = tmp_path / "tone.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=997:sample_rate=48000:duration=6",
                    "-af", "volume=-20dB,pan=stereo|c0=c0|c1=c0", str(f)], check=True)
    code, out = run("qc", "measure", str(f), "--target", "ebu-r128")
    data = json.loads(out)
    assert -40 < data["integrated"] < -10
    assert data["true_peak"] == pytest.approx(-38.0, abs=2.0)   # sine peak -18 dBFS minus 20 dB


# ---------------------------------------------------------------- shared helpers

@pytest.mark.parametrize("fps,tc", [(24, "01:00:00:00"), (25, "10:00:02:13"), (23.976, "00:59:59:23"),
                                    (29.97, "01:00:00;02"), (29.97, "00:10:00;00"), (59.94, "00:01:00;04")])
def test_timecode_round_trip(fps, tc):
    f = rc.tc_to_frames(tc, fps)
    assert rc.frames_to_tc(f, fps, drop=";" in tc) == tc


def test_drop_frame_values():
    assert rc.tc_to_frames("00:01:00;02", 29.97) == 1800
    assert rc.tc_to_frames("00:10:00;00", 29.97) == 17982
    assert rc.tc_to_frames("01:00:00;00", 29.97) == 107892


def test_plan_stops_at_failed_step():
    plan = rc.Plan("t")
    done = []
    plan.add("one", lambda: done.append(1) or True)
    plan.add("two", lambda: False)
    plan.add("three", lambda: done.append(3) or True)
    with pytest.raises(rc.ResolveError, match="Step 2 failed"):
        plan.execute(True, log=lambda *_: None)
    assert done == [1]
    assert plan.execute(False, log=lambda *_: None) == []


def test_srt_parse_with_speakers():
    segs = rc.parse_srt("1\n00:00:01,500 --> 00:00:04,000\nHost: Hello\n\n2\n00:00:04,000 --> 00:00:06,250\nno speaker\n")
    assert segs[0] == {"start": 1.5, "end": 4.0, "text": "Hello", "speaker": "Host", "silence": False}
    assert segs[1]["speaker"] is None and segs[1]["end"] == 6.25


# ---------------------------------------------------------------- contracts

SURFACE = json.load(open(os.path.join(ROOT, "api_surface.json")))["methods"]
METHOD_NAMES = {k.split(".")[1] for k in SURFACE}


def test_fake_only_implements_real_methods():
    missing = []
    for cls in (fake.Resolve, fake.ProjectManager, fake.Project, fake.MediaPool, fake.Folder,
                fake.MediaPoolItem, fake.Timeline, fake.TimelineItem):
        for attr in vars(cls):
            if attr[:1].isupper() and callable(getattr(cls, attr)):
                if f"{cls._api}.{attr}" not in SURFACE:
                    missing.append(f"{cls._api}.{attr}")
    assert not missing, f"fake has methods Resolve doesn't document: {missing}"


def test_scripts_call_only_documented_methods():
    unknown = set()
    py_builtins = {"Plan", "Step", "ResolveError", "Source", "DictWriter", "ArgumentParser"}
    for path in list(SCRIPTS.values()) + [os.path.join(os.path.dirname(SCRIPTS["qc"]), "resolve_common.py")]:
        src = open(path).read()
        for m in re.finditer(r"\.([A-Z][A-Za-z0-9]+)\(", src):
            if m.group(1) not in METHOD_NAMES and m.group(1) not in py_builtins:
                unknown.add(m.group(1))
    assert not unknown, f"calls not in Blackmagic's API docs: {sorted(unknown)}"


def test_scripts_never_reference_destructive_calls():
    for path in SCRIPTS.values():
        src = open(path).read()
        for bad in ("DeleteClips", "DeleteTimelines", "DeleteFolders", "DeleteAllRenderJobs", "ReplaceClip(",
                    "ClearTranscription", "DeleteProject", "DeleteMarkersByColor", "FlattenMulticam("):
            assert bad not in src, f"{os.path.basename(path)} mentions {bad}"


def test_skill_frontmatter():
    skills = sorted(os.listdir(os.path.join(ROOT, "skill")))
    assert skills == ["resolve-delivery-qc"]
    for s in skills:
        text = open(os.path.join(ROOT, "skill", s, "SKILL.md")).read()
        m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
        assert m, f"{s}: no frontmatter"
        fm = dict(line.split(":", 1) for line in m.group(1).splitlines() if ":" in line and not line.startswith(" "))
        fm = {k.strip(): v.strip() for k, v in fm.items()}
        assert fm.get("name") == s, f"{s}: name must equal the folder name"
        assert re.fullmatch(r"[a-z0-9-]{1,64}", fm["name"])
        assert 50 <= len(fm.get("description", "")) <= 1024, f"{s}: description length"
        assert "<" not in fm["description"] and ">" not in fm["description"]
        body = text[m.end():]
        assert "--apply" in body and "dry run" in body.lower(), f"{s}: must explain dry run / --apply"
        for ref in re.findall(r"scripts/([\w.]+\.py)", body):
            assert os.path.exists(os.path.join(ROOT, "skill", s, "scripts", ref)), f"{s}: missing {ref}"
