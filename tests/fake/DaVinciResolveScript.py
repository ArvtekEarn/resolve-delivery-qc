"""A fake DaVinciResolveScript for tests: an in-memory Resolve that records every API call.

It mirrors Blackmagic's documented object model (Resolve > ProjectManager > Project > MediaPool /
Folder / MediaPoolItem / Timeline / TimelineItem). Every public method here must exist in
api_surface.json (checked by tests/test_api_surface.py), so a script that passes against the fake
does not call methods Resolve doesn't have.

Behaviours copied from live measurements (samuelgursky/davinci-resolve-mcp api-limitations.md):
  * AppendToTimeline endFrame is EXCLUSIVE (duration = endFrame - startFrame);
  * an append whose record range overlaps an existing item on the same track is silently dropped;
  * a 21.1-only method called on an older build returns None (no exception), like a fabricated attribute;
  * GetRenderCodecs returns {description: id}; SetCurrentRenderFormatAndCodec accepts only ids.
"""
from __future__ import annotations

import itertools
import json
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
_SURFACE = json.load(open(os.path.join(_HERE, "..", "..", "api_surface.json")))["methods"]
V211_ONLY = {k for k, v in _SURFACE.items() if v["stub_21_1"] and not v["readme_2026_07"]}

CALLS: list = []          # (Class.Method, args, kwargs)
_ids = itertools.count(1)
STATE = {"version": [21, 1, 0, 14, ""], "studio": True}


def reset(version=(21, 1, 0, 14), studio=True):
    CALLS.clear()
    STATE["version"] = list(version) + [""]
    STATE["studio"] = studio


def called(name):
    return [c for c in CALLS if c[0] == name]


def _uid():
    return f"uid-{next(_ids)}"


class _Fake:
    _api = "?"

    def __getattribute__(self, name):
        attr = object.__getattribute__(self, name)
        if name[:1].isupper() and callable(attr):
            api = object.__getattribute__(self, "_api")
            key = f"{api}.{name}"

            def wrapper(*a, **kw):
                CALLS.append((key, a, kw))
                if key in V211_ONLY and tuple(STATE["version"][:2]) < (21, 1):
                    return None
                return attr(*a, **kw)
            return wrapper
        return attr


# ---------------------------------------------------------------- media pool

class MediaPoolItem(_Fake):
    _api = "MediaPoolItem"

    def __init__(self, name, props=None, transcription=None, kind="Video + Audio"):
        self.name = name
        self.props = {"Clip Name": name, "File Name": name, "File Path": f"/media/{name}",
                      "Type": kind, "FPS": 24.0, "Frames": "2400", "Start TC": "01:00:00:00",
                      "Online Status": "Online", "Usage": "0", "Resolution": "1920x1080",
                      "Audio Ch": "2", "Sample Rate": "48000"}
        self.props.update(props or {})
        self.transcription = transcription
        self.color = ""
        self.uid = _uid()
        self.metadata = {}
        self.timeline = None

    def GetName(self): return self.name
    def SetName(self, name): self.name = name; self.props["Clip Name"] = name; return True
    def GetMediaId(self): return self.uid
    def GetUniqueId(self): return self.uid
    def GetClipColor(self): return self.color
    def SetClipColor(self, c): self.color = c; return True
    def GetMetadata(self, key=None): return self.metadata.get(key, "") if key else dict(self.metadata)
    def GetTimeline(self): return self.timeline

    def GetClipProperty(self, key=None):
        return self.props.get(key, "") if key else dict(self.props)

    def GetTranscription(self, useNestedClipTranscription=False):
        return self.transcription or {}

    def TranscribeAudio(self, useSpeakerDetection=None, transcribeAsNestedClip=False):
        return STATE["studio"]


class Folder(_Fake):
    _api = "Folder"

    def __init__(self, name, clips=None, subs=None):
        self.name, self.clips, self.subs, self.uid = name, list(clips or []), list(subs or []), _uid()

    def GetName(self): return self.name
    def GetClipList(self): return list(self.clips)
    def GetSubFolderList(self): return list(self.subs)
    def GetUniqueId(self): return self.uid
    def GetIsFolderStale(self): return False
    def Export(self, path):
        with open(path, "w") as fh:
            fh.write("fake drb")
        return True


class MediaPool(_Fake):
    _api = "MediaPool"

    def __init__(self, project, root):
        self.project, self.root, self.current = project, root, root

    def GetRootFolder(self): return self.root
    def GetCurrentFolder(self): return self.current
    def SetCurrentFolder(self, f): self.current = f; return True

    def AddSubFolder(self, parent, name):
        f = Folder(name); parent.subs.append(f); return f

    def _folder_of(self, clip, folder=None):
        folder = folder or self.root
        if clip in folder.clips:
            return folder
        for s in folder.subs:
            r = self._folder_of(clip, s)
            if r:
                return r
        return None

    def MoveClips(self, clips, target):
        for c in clips:
            src = self._folder_of(c)
            if src is None:
                return False
            src.clips.remove(c); target.clips.append(c)
        return True

    def ExportMetadata(self, fileName, clips=None):
        with open(fileName, "w") as fh:
            fh.write("Clip Name\n" + "\n".join(c.GetName() for c in (clips or [])))
        return True

    def CreateEmptyTimeline(self, name):
        if name in {t.name for t in self.project.timelines}:
            return None
        fps = float(self.project.settings["timelineFrameRate"])
        tl = Timeline(name, fps=fps, project=self.project)
        self.project.timelines.append(tl)
        self.project.current_timeline = tl
        mpi = MediaPoolItem(name, kind="Timeline"); mpi.timeline = tl
        self.current.clips.append(mpi)
        return tl

    def AppendToTimeline(self, clipInfos):
        tl = self.project.current_timeline
        out = []
        for info in clipInfos:
            if not isinstance(info, dict):
                info = {"mediaPoolItem": info}
            mpi = info["mediaPoolItem"]
            start = int(info.get("startFrame", 0))
            end = int(info.get("endFrame", int(mpi.props["Frames"])))
            media = int(info.get("mediaType", 0))
            tidx = int(info.get("trackIndex", 1))
            kinds = {1: ["video"], 2: ["audio"]}.get(media, ["video", "audio"])
            for kind in kinds:
                track = tl.track(kind, tidx)
                rec = int(info.get("recordFrame", tl._track_end(kind, tidx)))
                # source frames -> timeline frames, floored when the rates differ (live-measured)
                dur = int((end - start) * tl.fps / float(mpi.props.get("FPS") or tl.fps) + 1e-6)
                if dur <= 0 or any(i.start < rec + dur and rec < i.end for i in track):
                    continue  # silently dropped, like Resolve
                item = TimelineItem(mpi.name, rec, rec + dur, mpi, kind=kind, src_start=start)
                track.append(item); track.sort(key=lambda i: i.start)
                mpi.props["Usage"] = str(int(mpi.props.get("Usage", "0")) + 1)
                out.append(item)
        return out

    def CreateMulticamClip(self, clips, options):
        if len(clips) < 2:
            return []
        frames = max(int(c.props["Frames"]) for c in clips)
        mc = MediaPoolItem(options.get("name", clips[0].name + " Multicam"),
                           {"Frames": str(frames), "Start TC": clips[0].props["Start TC"]}, kind="Multicam")
        mc.angles = list(clips)
        self.current.clips.append(mc)
        return [mc]


# ---------------------------------------------------------------- timeline

class TimelineItem(_Fake):
    _api = "TimelineItem"

    def __init__(self, name, start, end, mpi=None, kind="video", enabled=True, src_start=0):
        self.name, self.start, self.end, self.mpi, self.kind = name, start, end, mpi, kind
        self.enabled, self.uid, self.src_start = enabled, _uid(), src_start
        self.props = {"ZoomX": 1.0, "ZoomY": 1.0, "Pan": 0.0, "Tilt": 0.0, "AudioVolume": 0.0}
        self.markers = {}

    def GetName(self): return self.name
    def GetStart(self, subframePrecision=False): return self.start
    def GetEnd(self, subframePrecision=False): return self.end
    def GetDuration(self, subframePrecision=False): return self.end - self.start
    def GetMediaPoolItem(self): return self.mpi
    def GetClipEnabled(self): return self.enabled
    def SetClipEnabled(self, e): self.enabled = e; return True
    def GetUniqueId(self): return self.uid
    def GetSourceStartFrame(self): return self.src_start
    def GetSourceEndFrame(self): return self.src_start + (self.end - self.start)
    def GetType(self): return self.kind
    def GetProperty(self, key=None): return self.props.get(key) if key else dict(self.props)
    def SetProperty(self, key, value): self.props[key] = value; return True
    def GetProperties(self): return dict(self.props)
    def SetProperties(self, d): self.props.update(d); return True
    def AddMarker(self, frameId, color, name, note, duration, customData=None):
        self.markers[frameId] = {"color": color, "name": name, "note": note, "duration": duration,
                                 "customData": customData or ""}
        return True

    def PerformMulticamSmartSwitch(self, settings):
        return self.mpi is not None and self.mpi.props.get("Type") == "Multicam"


class Timeline(_Fake):
    _api = "Timeline"

    def __init__(self, name, fps=24.0, start_tc="01:00:00:00", project=None):
        self.name, self.fps, self.project = name, fps, project
        self.start_frame = 3600 * int(round(fps)) * int(start_tc[:2])
        self.tracks = {"video": [[]], "audio": [[]], "subtitle": []}
        self.settings = {"useCustomSettings": "0", "timelineFrameRate": str(fps),
                         "timelineResolutionWidth": "1920", "timelineResolutionHeight": "1080"}
        self.markers = {}
        self.track_enabled = {}
        self.uid = _uid()

    # helpers (lower-case: not API)
    def track(self, kind, idx):
        while len(self.tracks[kind]) < idx:
            self.tracks[kind].append([])
        return self.tracks[kind][idx - 1]

    def _track_end(self, kind, idx):
        t = self.track(kind, idx)
        return max([i.end for i in t], default=self.start_frame)

    def add(self, kind, idx, item):
        self.track(kind, idx).append(item); self.track(kind, idx).sort(key=lambda i: i.start)
        return item

    # API
    def GetName(self): return self.name
    def SetName(self, n): self.name = n; return True
    def GetUniqueId(self): return self.uid
    def GetStartFrame(self): return self.start_frame

    def GetEndFrame(self):
        ends = [i.end for k in ("video", "audio") for t in self.tracks[k] for i in t]
        return max(ends, default=self.start_frame)

    def GetStartTimecode(self): return "01:00:00:00"
    def GetTrackCount(self, kind): return len(self.tracks.get(kind, []))
    def GetItemListInTrack(self, kind, idx):
        t = self.tracks.get(kind, [])
        return list(t[idx - 1]) if 0 < idx <= len(t) else []

    def GetIsTrackEnabled(self, kind, idx): return self.track_enabled.get((kind, idx), True)
    def AddTrack(self, kind, subTrackType=None): self.tracks[kind].append([]); return True
    def GetSetting(self, key=None): return self.settings.get(key, "") if key else dict(self.settings)
    def SetSetting(self, key, value): self.settings[key] = str(value); return True
    def GetSettings(self): return dict(self.settings)
    def SetSettings(self, d): self.settings.update({k: str(v) for k, v in d.items()}); return True
    def GetMarkers(self): return dict(self.markers)

    def AddMarker(self, frameId, color, name, note, duration, customData=None):
        if frameId in self.markers:
            return False
        self.markers[frameId] = {"color": color, "name": name, "note": note, "duration": duration,
                                 "customData": customData or ""}
        return True

    def DeleteMarkerByCustomData(self, customData):
        for f, m in list(self.markers.items()):
            if m["customData"] == customData:
                del self.markers[f]; return True
        return False

    def DuplicateTimeline(self, name):
        import copy
        tl = Timeline(name, self.fps, project=self.project)
        tl.tracks = {k: [[copy.copy(i) for i in t] for t in v] for k, v in self.tracks.items()}
        for k in tl.tracks:
            for t in tl.tracks[k]:
                for i in t:
                    i.uid = _uid(); i.props = dict(i.props)
        tl.settings = dict(self.settings)
        self.project.timelines.append(tl)
        return tl

    def GetNormalizeAudioModes(self):
        return ["Sample Peak Program", "True Peak Program", "ITU-R BS.1770-4", "EBU R128", "ATSC A/85"]

    def NormalizeAudioLevel(self, items, options=None):
        if not items or (options and options.get("normalizationMode") not in self.GetNormalizeAudioModes()):
            return False
        for i in items:
            i.props["AudioVolume"] = -3.0
        return True

    def CreateSubtitlesFromAudio(self, settings=None):
        if not STATE["studio"]:
            return False
        self.tracks["subtitle"].append([TimelineItem("Subtitle 1", self.start_frame, self.GetEndFrame(), kind="subtitle")])
        return True

    def SetMarkInOut(self, markIn, markOut, markType=None): self.mark = (markIn, markOut); return True


# ---------------------------------------------------------------- project

RENDER_FORMATS = {"QuickTime": "mov", "MP4": "mp4", "MXF OP1A": "mxf", "Wave": "wav"}
RENDER_CODECS = {
    "mp4": {"H.264": "H264", "H.265": "H265", "AV1": "AV1"},
    "mov": {"Apple ProRes 422 HQ": "ProRes422HQ", "Apple ProRes 422": "ProRes422", "H.264": "H264"},
    "mxf": {"Avid DNxHD 220x": "DNxHD220x", "XDCAM HD422": "XDCAMHD422"},
    "wav": {},
}


class Project(_Fake):
    _api = "Project"

    def __init__(self, name, fps=24.0):
        self.name = name
        self.settings = {"timelineFrameRate": str(fps), "timelineResolutionWidth": "1920",
                         "timelineResolutionHeight": "1080"}
        self.timelines, self.current_timeline = [], None
        self.media_pool = MediaPool(self, Folder("Master"))
        self.render = {"format": None, "codec": None, "settings": {}, "jobs": [], "preset": None}
        self.uid = _uid()

    def GetName(self): return self.name
    def GetUniqueId(self): return self.uid
    def GetMediaPool(self): return self.media_pool
    def GetTimelineCount(self): return len(self.timelines)
    def GetTimelineByIndex(self, i): return self.timelines[i - 1] if 0 < i <= len(self.timelines) else None
    def GetCurrentTimeline(self): return self.current_timeline
    def SetCurrentTimeline(self, tl): self.current_timeline = tl; return True
    def GetSetting(self, key=None): return self.settings.get(key, "") if key else dict(self.settings)
    def GetSettings(self): return dict(self.settings)
    def GetRenderFormats(self): return dict(RENDER_FORMATS)
    def GetRenderCodecs(self, ext): return dict(RENDER_CODECS.get(ext, {}))
    def GetRenderPresetList(self): return ["YouTube - 1080p", "H.264 Master", "ProRes 422 HQ", "Audio Only"]
    def LoadRenderPreset(self, name): self.render["preset"] = name; return name in self.GetRenderPresetList()
    def SetCurrentRenderMode(self, mode): self.render["mode"] = mode; return True

    def SetCurrentRenderFormatAndCodec(self, fmt, codec):
        if fmt not in RENDER_CODECS or codec not in RENDER_CODECS[fmt].values():
            return False
        self.render["format"], self.render["codec"] = fmt, codec
        return True

    def SetRenderSettings(self, s):
        if "CustomName" in s and not s["CustomName"]:
            return False
        self.render["settings"].update(s); return True

    def AddRenderJob(self):
        if not self.render["settings"].get("TargetDir"):
            return ""
        jid = _uid()
        self.render["jobs"].append({"JobId": jid, "TimelineName": self.current_timeline.name,
                                    "TargetDir": self.render["settings"]["TargetDir"],
                                    "OutputFilename": self.render["settings"].get("CustomName", self.current_timeline.name),
                                    "VideoFormat": self.render["format"], "VideoCodec": self.render["codec"],
                                    "settings": dict(self.render["settings"])})
        return jid

    def GetRenderJobList(self): return [dict(j) for j in self.render["jobs"]]
    def StartRendering(self, jobIds, isInteractiveMode=False): self.rendered = list(jobIds); return True
    def IsRenderingInProgress(self): return False
    def GetRenderJobStatus(self, jid): return {"JobStatus": "Complete", "CompletionPercentage": 100}


class ProjectManager(_Fake):
    _api = "ProjectManager"

    def __init__(self, project): self.project = project
    def GetCurrentProject(self): return self.project
    def SaveProject(self): return self.project.name != "Untitled Project"


class Resolve(_Fake):
    _api = "Resolve"

    def __init__(self, project):
        self.pm = ProjectManager(project)
        for n in ["MULTICAM_ANGLE_SYNC_TIMECODE", "MULTICAM_ANGLE_SYNC_AUDIO", "MULTICAM_AUDIO_REFERENCE",
                  "MULTICAM_ANGLE_NAME_CLIP", "SMART_SWITCH_QUALITY_BETTER", "SMART_SWITCH_WIDE_ANGLE_FREQ_MEDIUM",
                  "NORMALIZE_AUDIO_SET_LEVEL_INDEPENDENT", "SUBTITLE_LANGUAGE", "SUBTITLE_CAPTION_PRESET",
                  "SUBTITLE_CHARS_PER_LINE", "SUBTITLE_LINE_BREAK", "AUTO_CAPTION_AUTO",
                  "AUTO_CAPTION_SUBTITLE_DEFAULT", "AUTO_CAPTION_LINE_DOUBLE", "AUTO_CAPTION_LINE_SINGLE"]:
            setattr(self, n, float(abs(hash(n)) % 1000))

    def GetProjectManager(self): return self.pm
    def GetVersion(self): return list(STATE["version"])
    def GetVersionString(self): return ".".join(map(str, STATE["version"][:4]))
    def GetProductName(self): return "DaVinci Resolve Studio" if STATE["studio"] else "DaVinci Resolve"
    def IsStudio(self): return STATE["studio"]


_CURRENT = {"resolve": None}


def install(project):
    """Make scriptapp('Resolve') return a fake Resolve around this project."""
    _CURRENT["resolve"] = Resolve(project)
    return _CURRENT["resolve"]


def scriptapp(name):
    return _CURRENT["resolve"] if name == "Resolve" else None
