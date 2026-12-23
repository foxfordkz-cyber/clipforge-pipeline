"""clipforge-pipeline timeline models (Pydantic v2).

This module is the single source of truth for the timeline format.
`Timeline.model_json_schema()` generates the JSON Schema published in TIMELINE_SPEC.md.
Cross-field rules live in `@model_validator`s and are enforced by Pydantic only
(JSON Schema cannot express them); they are listed in TIMELINE_SPEC.md section 3.
"""
from __future__ import annotations

import math
from typing import Annotated, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

# --------------------------------------------------------------------------- #
# Primitive types
# --------------------------------------------------------------------------- #
HexColor = Annotated[
    str,
    Field(
        pattern=r"^#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$",
        description="#RRGGBB or #RRGGBBAA (AA = opacity, FF = opaque).",
        examples=["#FFD400", "#00000099"],
    ),
]
Ident = Annotated[
    str,
    Field(
        pattern=r"^[a-z0-9][a-z0-9_\-]{0,63}$",
        description="Lowercase identifier, unique within its collection.",
    ),
]
Seconds = Annotated[float, Field(ge=0, le=3600, description="Seconds, >= 0.")]
PositiveSeconds = Annotated[float, Field(gt=0, le=600, description="Seconds, > 0.")]
AssetPath = Annotated[
    str,
    Field(
        min_length=1,
        max_length=1024,
        # ':' would let a path name an FFmpeg protocol (file:, http:, concat:) or a Windows drive
        pattern=r"^(?!/)(?![\s\S]*(?:\.\.|[\x00-\x1f\\:]))[\s\S]+$",
        description="Path relative to the job's asset root, with '/' separators. "
        "No absolute paths, '..', ':', backslashes or control characters.",
    ),
]

XFADE_TRANSITIONS = (
    "fade", "fadeblack", "fadewhite", "fadegrays", "fadefast", "fadeslow", "dissolve",
    "wipeleft", "wiperight", "wipeup", "wipedown",
    "slideleft", "slideright", "slideup", "slidedown",
    "smoothleft", "smoothright", "smoothup", "smoothdown",
    "circleopen", "circleclose", "radial", "pixelize", "hblur", "zoomin",
    "squeezeh", "squeezev", "coverup", "coverdown", "revealup", "revealdown",
)
TransitionType = Literal[
    "cut",
    "fade", "fadeblack", "fadewhite", "fadegrays", "fadefast", "fadeslow", "dissolve",
    "wipeleft", "wiperight", "wipeup", "wipedown",
    "slideleft", "slideright", "slideup", "slidedown",
    "smoothleft", "smoothright", "smoothup", "smoothdown",
    "circleopen", "circleclose", "radial", "pixelize", "hblur", "zoomin",
    "squeezeh", "squeezev", "coverup", "coverdown", "revealup", "revealdown",
]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, regex_engine="python-re")


# --------------------------------------------------------------------------- #
# project / canvas
# --------------------------------------------------------------------------- #
class Project(Strict):
    id: Ident
    title: Annotated[str, Field(min_length=1, max_length=200)]
    description: Optional[Annotated[str, Field(max_length=2000)]] = None
    author: Optional[Annotated[str, Field(max_length=200)]] = None
    language: Annotated[str, Field(pattern=r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")] = "en"
    tags: Annotated[list[Annotated[str, Field(min_length=1, max_length=40)]], Field(max_length=20)] = []


SafeZoneProfile = Literal["composite", "tiktok", "reels", "shorts", "none"]


class Canvas(Strict):
    width: Literal[720, 1080] = 1080
    height: Literal[1280, 1920] = 1920
    fps: Literal[30, 60] = 30
    background_color: HexColor = "#000000"
    safe_zone: SafeZoneProfile = Field(
        "composite",
        description="Which UI safe-zone table drives default caption margins (TIMELINE_SPEC.md §4).",
    )
    pixel_format: Literal["yuv420p"] = "yuv420p"

    @model_validator(mode="after")
    def _vertical_9_16(self) -> "Canvas":
        if self.width * 16 != self.height * 9:
            raise ValueError("canvas must be 9:16 (1080x1920 or 720x1280)")
        return self


# --------------------------------------------------------------------------- #
# audio
# --------------------------------------------------------------------------- #
class Ducking(Strict):
    """Sidechain-compress THIS track whenever any track in `under` is active."""

    under: Annotated[list[Ident], Field(min_length=1, max_length=8)]
    threshold_db: Annotated[float, Field(ge=-60, le=0)] = -30.0
    ratio: Annotated[float, Field(ge=1, le=20)] = 8.0
    attack_ms: Annotated[float, Field(ge=0.01, le=2000)] = 20.0
    release_ms: Annotated[float, Field(ge=0.01, le=9000)] = 400.0
    makeup_db: Annotated[float, Field(ge=0, le=36)] = 0.0
    knee: Annotated[float, Field(ge=1, le=8)] = 2.82843


AudioRole = Literal["voiceover", "music", "ambient", "sfx"]


class AudioTrack(Strict):
    id: Ident
    role: AudioRole
    src: AssetPath
    start: Seconds = Field(0.0, description="Position of the clip on the OUTPUT timeline.")
    trim_in: Seconds = Field(0.0, description="Seconds skipped at the head of the source.")
    duration: Optional[PositiveSeconds] = Field(
        None, description="Clip length; null = until source ends (or timeline ends if loop)."
    )
    gain_db: Annotated[float, Field(ge=-60, le=20)] = 0.0
    fade_in: Seconds = 0.0
    fade_out: Seconds = 0.0
    loop: bool = False
    required: bool = Field(
        True,
        description="If false and the file is missing/unreadable, the track is replaced by silence "
        "(anullsrc) and a warning is attached to the job instead of failing it.",
    )
    ducking: Optional[Ducking] = None

    @model_validator(mode="after")
    def _ducking_roles(self) -> "AudioTrack":
        if self.ducking and self.role not in ("music", "ambient"):
            raise ValueError(f"audio track '{self.id}': ducking is only allowed on music/ambient tracks")
        if self.ducking and self.id in self.ducking.under:
            raise ValueError(f"audio track '{self.id}': cannot duck under itself")
        return self


# --------------------------------------------------------------------------- #
# scenes
# --------------------------------------------------------------------------- #
class Point(Strict):
    x: Annotated[float, Field(ge=0, le=1)] = 0.5
    y: Annotated[float, Field(ge=0, le=1)] = 0.5


class KenBurns(Strict):
    zoom_start: Annotated[float, Field(ge=1, le=4)] = 1.0
    zoom_end: Annotated[float, Field(ge=1, le=4)] = 1.12
    focus_start: Point = Point()
    focus_end: Point = Point()
    easing: Literal["linear", "ease_in_out", "ease_out"] = "ease_in_out"
    supersample: Literal[1, 2, 4, 6, 8] = Field(
        4,
        description="Upscale factor applied before zoompan. zoompan rounds its crop window to whole "
        "input pixels; at N x the rounding step is 1/N output pixel, which removes visible shake.",
    )


class Grade(Strict):
    brightness: Annotated[float, Field(ge=-1, le=1)] = 0.0
    contrast: Annotated[float, Field(ge=0, le=3)] = 1.0
    saturation: Annotated[float, Field(ge=0, le=3)] = 1.0
    gamma: Annotated[float, Field(ge=0.1, le=10)] = 1.0


class Vignette(Strict):
    angle: Annotated[float, Field(gt=0, le=1.5707963)] = Field(0.6283185, description="Radians; PI/5 default.")


class SceneFx(Strict):
    grade: Optional[Grade] = None
    vignette: Optional[Vignette] = None
    grain: Optional[Annotated[int, Field(ge=1, le=60)]] = Field(None, description="noise=alls strength.")


class Callout(Strict):
    """On-screen text rendered by the same ASS pass as the captions (style 'Callout')."""

    text: Annotated[str, Field(min_length=1, max_length=120)]
    start: Seconds = Field(0.0, description="Relative to the scene's start on the output timeline.")
    end: Optional[PositiveSeconds] = Field(None, description="Relative; null = scene end.")
    anchor: Annotated[int, Field(ge=1, le=9)] = Field(8, description="ASS numpad alignment.")
    x: Optional[Annotated[int, Field(ge=0, le=1080)]] = None
    y: Optional[Annotated[int, Field(ge=0, le=1920)]] = None
    monospace: bool = False
    font_size: Optional[Annotated[int, Field(ge=12, le=200)]] = Field(None, description="Overrides the callout style size.")

    @model_validator(mode="after")
    def _position(self) -> "Callout":
        if (self.x is None) != (self.y is None):
            raise ValueError("a callout position needs both x and y")
        return self


FitMode = Literal["cover", "contain", "blur_pad"]


class _SceneBase(Strict):
    id: Ident
    duration: Optional[PositiveSeconds] = Field(None, description="Exactly one of duration / duration_beats.")
    duration_beats: Optional[Annotated[float, Field(gt=0, le=512)]] = None
    fit: FitMode = "cover"
    fx: Optional[SceneFx] = None
    callouts: Annotated[list[Callout], Field(max_length=20)] = []

    @model_validator(mode="after")
    def _one_duration(self):
        if (self.duration is None) == (self.duration_beats is None):
            raise ValueError(f"scene '{self.id}': set exactly one of duration / duration_beats")
        return self


class ImageScene(_SceneBase):
    type: Literal["image"]
    src: AssetPath
    motion: Optional[KenBurns] = KenBurns()


class VideoScene(_SceneBase):
    type: Literal["video"]
    src: AssetPath
    trim_in: Seconds = 0.0
    speed: Annotated[float, Field(ge=0.25, le=4)] = 1.0
    loop_if_short: bool = Field(True, description="Loop the clip if it is shorter than the scene; else freeze last frame.")


class ColorScene(_SceneBase):
    type: Literal["color"]
    color: HexColor = "#000000"


Scene = Annotated[Union[ImageScene, VideoScene, ColorScene], Field(discriminator="type")]


class Transition(Strict):
    from_scene: Ident
    to_scene: Ident
    type: TransitionType = "fade"
    duration: Annotated[float, Field(ge=0, le=5)] = 0.5


class BeatGrid(Strict):
    bpm: Annotated[float, Field(ge=40, le=240)]
    offset: Seconds = Field(0.0, description="Output time of beat 0.")


# --------------------------------------------------------------------------- #
# subtitles
# --------------------------------------------------------------------------- #
class SubtitleStyle(Strict):
    # a comma or a line break would end the field in the subtitle file
    font_family: Annotated[str, Field(max_length=100, pattern=r"^(?![\s\S]*[,\x00-\x1f])[\s\S]+$")] = "Inter"
    font_file: Optional[AssetPath] = Field(None, description="Optional font file shipped with the job (copied into fontsdir).")
    font_size: Annotated[int, Field(ge=12, le=200)] = 76
    bold: bool = True
    italic: bool = False
    uppercase: bool = False
    letter_spacing: Annotated[float, Field(ge=-10, le=40)] = 0.0
    primary_color: HexColor = Field("#FFFFFF", description="Base text colour (unsung / inactive words).")
    highlight_color: HexColor = Field("#FFD400", description="Active or already-sung word colour.")
    outline_color: HexColor = "#000000"
    shadow_color: HexColor = "#00000080"
    outline: Annotated[float, Field(ge=0, le=20)] = 6.0
    shadow: Annotated[float, Field(ge=0, le=20)] = 0.0
    box: bool = Field(False, description="Opaque box behind text (ASS BorderStyle=3); box uses outline_color.")
    alignment: Annotated[int, Field(ge=1, le=9)] = 2
    margin_l: Optional[Annotated[int, Field(ge=0, le=1080)]] = None
    margin_r: Optional[Annotated[int, Field(ge=0, le=1080)]] = None
    margin_v: Optional[Annotated[int, Field(ge=0, le=1920)]] = None
    max_chars_per_line: Annotated[int, Field(ge=6, le=60)] = 18
    max_lines: Literal[1, 2, 3] = 2
    pop_scale: Annotated[int, Field(ge=100, le=160)] = 112


class Word(Strict):
    text: Annotated[str, Field(min_length=1, max_length=64)]
    start: Seconds
    end: PositiveSeconds


class SubtitleSegment(Strict):
    start: Seconds
    end: PositiveSeconds
    words: Annotated[list[Word], Field(min_length=1, max_length=40)]

    @model_validator(mode="after")
    def _words_inside(self) -> "SubtitleSegment":
        if self.end <= self.start:
            raise ValueError("segment end must be after start")
        prev_end = self.start
        for w in self.words:
            if w.end <= w.start:
                raise ValueError(f"word '{w.text}': end must be after start")
            if w.start < prev_end - 1e-6 or w.end > self.end + 1e-6:
                raise ValueError(f"word '{w.text}' overlaps the previous word or leaves its segment")
            prev_end = w.end
        return self


SubtitleMode = Literal["karaoke_fill", "karaoke_sweep", "active_word", "word_pop", "static"]


class Subtitles(Strict):
    enabled: bool = True
    mode: SubtitleMode = "active_word"
    source: Literal["inline", "file"] = "inline"
    file: Optional[AssetPath] = Field(None, description="'.ass' (burned as-is) or '.words.json' (list of segments).")
    style: SubtitleStyle = SubtitleStyle()
    callout_style: Optional[SubtitleStyle] = None
    segments: Annotated[list[SubtitleSegment], Field(max_length=2000)] = []

    @model_validator(mode="after")
    def _source(self) -> "Subtitles":
        if self.source == "file" and not self.file:
            raise ValueError("subtitles.source='file' requires subtitles.file")
        if self.source == "inline" and self.file:
            raise ValueError("subtitles.file is only used with source='file'")
        last = -1.0
        for s in self.segments:
            if s.start < last - 1e-6:
                raise ValueError("subtitle segments must be sorted and non-overlapping")
            last = s.end
        return self


# --------------------------------------------------------------------------- #
# export
# --------------------------------------------------------------------------- #
class Loudness(Strict):
    integrated_lufs: Annotated[float, Field(ge=-70, le=-5)] = -14.0
    true_peak_dbtp: Annotated[float, Field(ge=-9, le=0)] = -1.5
    lra: Annotated[float, Field(ge=1, le=50)] = 11.0
    two_pass: bool = True


class ExportPreset(Strict):
    name: Annotated[str, Field(min_length=1, max_length=64)] = "vertical_1080p"
    container: Literal["mp4", "mov"] = "mp4"
    video_codec: Literal["libx264", "libx265"] = "libx264"
    crf: Annotated[int, Field(ge=0, le=51)] = 18
    preset: Literal["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"] = "medium"
    profile: Literal["high", "main"] = "high"
    level: Literal["4.0", "4.1", "4.2", "5.0", "5.1"] = "4.2"
    max_bitrate_kbps: Optional[Annotated[int, Field(ge=1000, le=100000)]] = None
    gop_seconds: Annotated[float, Field(gt=0, le=10)] = 2.0
    audio_codec: Literal["aac"] = "aac"
    audio_bitrate_kbps: Literal[128, 160, 192, 256, 320] = 192
    sample_rate: Literal[44100, 48000] = 48000
    loudness: Loudness = Loudness()
    faststart: bool = True


# --------------------------------------------------------------------------- #
# root
# --------------------------------------------------------------------------- #
class Timeline(Strict):
    schema_version: Literal["1.0"] = "1.0"
    project: Project
    canvas: Canvas = Canvas()
    beat_grid: Optional[BeatGrid] = None
    audio_tracks: Annotated[list[AudioTrack], Field(max_length=16)] = []
    scenes: Annotated[list[Scene], Field(min_length=1, max_length=500)]
    transitions: Annotated[list[Transition], Field(max_length=499)] = []
    subtitles: Optional[Subtitles] = None
    export_preset: ExportPreset = ExportPreset()

    # ---- derived values -------------------------------------------------- #
    def frame(self) -> float:
        return 1.0 / self.canvas.fps

    def q(self, t: float) -> float:
        """Quantise seconds to the frame grid."""
        return round(t * self.canvas.fps) / self.canvas.fps

    def scene_durations(self) -> list[float]:
        out = []
        for s in self.scenes:
            d = s.duration if s.duration is not None else s.duration_beats * 60.0 / self.beat_grid.bpm
            out.append(self.q(d))
        return out

    def transition_durations(self) -> list[float]:
        """t[k] = overlap between scene k and k+1 (0 for a cut / missing entry)."""
        by_pair = {(t.from_scene, t.to_scene): t for t in self.transitions}
        out = []
        for a, b in zip(self.scenes, self.scenes[1:]):
            t = by_pair.get((a.id, b.id))
            out.append(0.0 if t is None or t.type == "cut" else self.q(t.duration))
        return out

    def scene_starts(self) -> list[float]:
        """S_k on the output timeline = sum_{i<k} (d_i - t_i)."""
        d, t = self.scene_durations(), self.transition_durations()
        starts, acc = [], 0.0
        for k in range(len(d)):
            starts.append(acc)
            if k < len(t):
                acc += d[k] - t[k]
        return starts

    def xfade_offsets(self) -> list[float]:
        """offset_k = sum_{i<=k} d_i - sum_{i<=k} t_i  (start of transition k on the output timeline)."""
        d, t = self.scene_durations(), self.transition_durations()
        return [sum(d[: k + 1]) - sum(t[: k + 1]) for k in range(len(t))]

    def total_duration(self) -> float:
        d, t = self.scene_durations(), self.transition_durations()
        return sum(d) - sum(t)

    # ---- cross-field rules ------------------------------------------------ #
    @model_validator(mode="after")
    def _cross_checks(self) -> "Timeline":
        fps = self.canvas.fps
        one_frame = 1.0 / fps

        scene_ids = [s.id for s in self.scenes]
        if len(set(scene_ids)) != len(scene_ids):
            raise ValueError("scene ids must be unique")
        track_ids = [a.id for a in self.audio_tracks]
        if len(set(track_ids)) != len(track_ids):
            raise ValueError("audio track ids must be unique")

        if any(s.duration_beats is not None for s in self.scenes) and self.beat_grid is None:
            raise ValueError("scenes use duration_beats but beat_grid is missing")

        for a in self.audio_tracks:
            if a.ducking:
                for ref in a.ducking.under:
                    if ref not in track_ids:
                        raise ValueError(f"audio track '{a.id}' ducks under unknown track '{ref}'")
            if a.fade_in + a.fade_out > (a.duration or math.inf):
                raise ValueError(f"audio track '{a.id}': fades longer than the clip")

        index = {sid: i for i, sid in enumerate(scene_ids)}
        seen = set()
        for tr in self.transitions:
            if tr.from_scene not in index or tr.to_scene not in index:
                raise ValueError(f"transition {tr.from_scene}->{tr.to_scene}: unknown scene")
            if index[tr.to_scene] != index[tr.from_scene] + 1:
                raise ValueError(f"transition {tr.from_scene}->{tr.to_scene}: scenes must be consecutive")
            if (tr.from_scene, tr.to_scene) in seen:
                raise ValueError(f"duplicate transition {tr.from_scene}->{tr.to_scene}")
            seen.add((tr.from_scene, tr.to_scene))
            if tr.type == "cut" and tr.duration != 0:
                raise ValueError(f"transition {tr.from_scene}->{tr.to_scene}: a cut must have duration 0")
            if tr.type != "cut" and tr.duration < one_frame:
                raise ValueError(f"transition {tr.from_scene}->{tr.to_scene}: duration must be >= 1 frame")

        d, t = self.scene_durations(), self.transition_durations()
        for k, dk in enumerate(d):
            if dk < one_frame:
                raise ValueError(f"scene '{scene_ids[k]}' is shorter than one frame")
            t_in = t[k - 1] if k > 0 else 0.0
            t_out = t[k] if k < len(t) else 0.0
            # each scene must keep >= 1 frame that is not shared with a neighbour
            if t_in + t_out > dk - one_frame + 1e-9:
                raise ValueError(
                    f"scene '{scene_ids[k]}' ({dk:.3f}s) is too short for its transitions "
                    f"({t_in:.3f}s in + {t_out:.3f}s out)"
                )

        if self.export_preset.video_codec == "libx264":
            # H.264 MaxMBPS: 1080x1920 = 8160 macroblocks. L4.0/4.1 -> 245760 MB/s -> 30.1 fps max.
            if self.canvas.width == 1080 and fps == 60 and self.export_preset.level in ("4.0", "4.1"):
                raise ValueError("1080x1920@60 needs H.264 level >= 4.2")

        total = self.total_duration()
        if self.subtitles:
            for seg in self.subtitles.segments:
                if seg.end > total + one_frame:
                    raise ValueError(f"subtitle segment ending at {seg.end}s is past the timeline end {total:.3f}s")
        for k, s in enumerate(self.scenes):
            for c in s.callouts:
                end = d[k] if c.end is None else c.end
                if end <= c.start:
                    raise ValueError(f"scene '{s.id}': callout end must be after start")
                if end > d[k] + 1e-6:
                    raise ValueError(f"scene '{s.id}': callout runs past the scene")
        return self


def json_schema() -> dict:
    schema = Timeline.model_json_schema()
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://raw.githubusercontent.com/foxfordkz-cyber/clipforge-pipeline/main/schema/timeline-1.0.schema.json",
        **schema,
    }
