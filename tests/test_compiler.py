"""The FFmpeg arguments and the timing arithmetic, without running FFmpeg."""
import json
import re
from pathlib import Path

import pytest

from clipforge import captions, compiler
from clipforge.compiler import Media, RenderError
from clipforge.timeline.models import Timeline

ROOT = Path(__file__).parent.parent
TEMPLATES = sorted((ROOT / "templates").glob("*.json"))
HOSTILE = "';[x]\\:%d,{\\c&H0000FF&}\"\r\nDialogue: 0,0:00:00.00,0:00:09.00,Caption,,0,0,0,,Ә|Ж"


def load(path: Path) -> Timeline:
    return Timeline.model_validate_json(path.read_bytes())


def media_for(tl: Timeline, seconds: float = 60.0) -> dict:
    found = {s.src: Media(Path("/m") / s.src, seconds) for s in tl.scenes if s.type != "color"}
    return found | {compiler.sound_of(a.src): Media(Path("/m") / a.src, seconds) if a.required else None for a in tl.audio_tracks}


def graph(args: list[str]) -> str:
    return args[args.index("-filter_complex") + 1]


def timeline(**changes) -> Timeline:
    return Timeline.model_validate({
        "project": {"id": "t", "title": "t"},
        "scenes": [{"id": "a", "type": "color", "duration": 2}, {"id": "b", "type": "color", "duration": 2}],
    } | changes)


def track(name: str, **changes) -> dict:
    return {"id": name, "role": "music", "src": f"{name}.wav"} | changes


@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: p.stem)
def test_template_compiles_to_a_connected_graph_with_the_right_timing(path):
    tl = load(path)
    compiler.check_supported(tl)
    args = compiler.compile_render(tl, media_for(tl), "out.mp4", loudness=compiler.loudnorm(tl), captions=True)
    g = graph(args)

    # every stream is made once and used once; inputs exist
    labels = re.findall(r"\[([a-z]\w*)\]", g)
    assert sorted(labels + ["vout", "aout"]) == sorted(2 * list(dict.fromkeys(labels)))
    assert sorted({int(n) for n in re.findall(r"\[(\d+):[va]\]", g)}) == list(range(args.count("-i")))

    fps = tl.canvas.fps
    frames = [int(n) for n in re.findall(r"trim=end_frame=(\d+)", g)]
    assert frames == [round(d * fps) for d in tl.scene_durations()]
    offsets = [float(x) for x in re.findall(r"xfade=.*?:offset=([\d.]+)", g)]
    overlaps = tl.transition_durations()
    assert offsets == pytest.approx([o for o, t in zip(tl.xfade_offsets(), overlaps) if t], abs=1e-6)
    assert g.count("concat=n=2") == overlaps.count(0)
    assert float(args[args.index("-t", args.index("[aout]")) + 1]) == pytest.approx(tl.total_duration(), abs=1e-6)


def test_the_example_in_the_spec_is_what_the_compiler_emits():
    tl = load(ROOT / "templates" / "educational_explainer.json")
    measured = {"input_i": "-19.59", "input_tp": "-10.00", "input_lra": "1.00", "input_thresh": "-29.59",
                "target_offset": "0.09"}
    args = compiler.compile_render(tl, media_for(tl), "out.mp4", loudness=compiler.loudnorm(tl, measured), captions=True)
    spec = (ROOT / "TIMELINE_SPEC.md").read_text(encoding="utf-8")
    block = spec.split("## 6. A complete compiled example")[1].split("```")[1]
    lines = [line for line in block.strip().splitlines() if not line.startswith("…")]
    assert len(lines) > 10
    emitted = graph(args).splitlines()
    assert [line for line in lines if line not in emitted] == []


def test_rounding_does_not_build_up_over_many_scenes():
    n = 200
    tl = timeline(
        canvas={"fps": 30},
        scenes=[{"id": f"s{i}", "type": "color", "duration": 1.01} for i in range(n)],
        transitions=[{"from_scene": f"s{i}", "to_scene": f"s{i + 1}", "type": "fade", "duration": 0.11}
                     for i in range(n - 1)])
    offsets = re.findall(r":offset=([\d.]+)", graph(compiler.compile_render(tl, {}, "o.mp4")))
    # 1.01 s is 30 frames and 0.11 s is 3 frames, so transitions start every 27 frames, exactly
    assert [round(float(x) * 30, 3) for x in offsets] == [27 * (i + 1) for i in range(n - 1)]


def test_text_from_the_timeline_never_reaches_the_command():
    def build(text: str, font: str) -> tuple[Timeline, list[str]]:
        tl = timeline(
            project={"id": "t", "title": text, "description": text, "author": text},
            scenes=[{"id": "a", "type": "color", "duration": 4, "callouts": [{"text": text}]}],
            subtitles={"mode": "static", "style": {"font_family": font, "max_chars_per_line": 60},
                       "segments": [{"start": 0, "end": 2, "words": [{"text": text[:58], "start": 0, "end": 2}]}]})
        return tl, compiler.compile_render(tl, {}, "out.mp4", captions=True)

    hostile, hostile_args = build(HOSTILE, "a':;[b]\\%")
    harmless, harmless_args = build("hello", "Inter")
    assert hostile_args == harmless_args
    # and in the subtitle file it cannot add a line
    assert len(captions.build_ass(hostile).splitlines()) == len(captions.build_ass(harmless).splitlines())


def test_file_names_are_separate_arguments_and_not_patterns():
    name = "кадр 'a%03d' [x];,=.png"
    tl = timeline(scenes=[{"id": "a", "type": "image", "src": name, "duration": 1}])
    args = compiler.compile_render(tl, {name: Media(Path("/m") / name)}, "out.mp4")
    assert args[args.index("-i") + 1] == str(Path("/m") / name)
    assert args[args.index("-pattern_type") + 1] == "none"
    assert "кадр" not in graph(args)


@pytest.mark.parametrize(("changes", "feature"), [
    ({"export_preset": {"video_codec": "libx265"}}, "libx265"),
    ({"export_preset": {"container": "mov"}}, "'mov'"),
    ({"subtitles": {"source": "file", "file": "x.ass"}}, "subtitles.source 'file'"),
    ({"subtitles": {"style": {"font_file": "x.ttf"}}}, "font_file"),
    ({"subtitles": {"callout_style": {"font_file": "x.ttf"}}}, "font_file"),
    ({"beat_grid": {"bpm": 120, "offset": 0.5}}, "beat_grid.offset"),
    ({"canvas": {"background_color": "#00000080"}}, "canvas.background_color"),
    ({"scenes": [{"id": "sky", "type": "color", "color": "#11223344", "duration": 1}]}, "scene 'sky'"),
])
def test_unsupported_feature_is_refused_by_name(changes, feature):
    with pytest.raises(RenderError, match="not supported") as e:
        compiler.check_supported(timeline(**changes))
    assert feature in str(e.value)


def test_no_sound_becomes_a_silent_track():
    g = graph(compiler.compile_render(timeline(), {}, "o.mp4", loudness="loudnorm=I=-14"))
    assert "anullsrc=r=48000:cl=stereo,aresample=48000,atrim=end=4[aout]" in g and "loudnorm" not in g


def test_missing_optional_track_keeps_the_shape_of_the_mix():
    tl = timeline(audio_tracks=[track("vo", required=False), track("bed", ducking={"under": ["vo"]})])
    args = compiler.compile_render(tl, {compiler.sound_of("vo.wav"): None, compiler.sound_of("bed.wav"): Media(Path("/bed.wav"), 9)}, "o.mp4")
    assert "anullsrc=r=48000:cl=stereo,atrim=end=4,asplit=2[a0][a0key1]" in graph(args)
    assert "[a0][a1duck]amix=inputs=2" in graph(args)
    assert args.count("-i") == 1


def test_a_track_can_duck_under_two_others_and_one_can_duck_two():
    tl = timeline(audio_tracks=[
        track("vo"), track("fx"),
        track("bed", ducking={"under": ["vo", "fx", "vo"]}), track("room", ducking={"under": ["vo"]})])
    g = graph(compiler.compile_render(tl, media_for(tl), "o.mp4"))
    assert "asplit=3[a0][a0key2][a0key3]" in g and "asplit=2[a1][a1key2]" in g
    assert "[a0key2][a1key2]amix=inputs=2:normalize=0[a2keys]" in g
    assert "[a2][a2keys]sidechaincompress=" in g and "[a3][a0key3]sidechaincompress=" in g


@pytest.mark.parametrize(("changes", "file_seconds", "fade_start"), [
    ({}, 60, 3),  # cut at the end of the video
    ({}, 2.5, 1.5),  # the file ends first
    ({"duration": 2}, 60, 1),
    ({"start": 1.5}, 60, 1.5),
    ({"trim_in": 1}, 3, 1),
    ({"loop": True}, 0.5, 3),  # a loop has no end of its own
])
def test_fade_out_ends_with_the_sound_that_is_heard(changes, file_seconds, fade_start):
    tl = timeline(audio_tracks=[track("m", fade_out=1, **changes)])
    assert f"afade=t=out:st={fade_start}:d=1" in graph(compiler.compile_render(tl, media_for(tl, file_seconds), "o.mp4"))


@pytest.mark.parametrize(("changes", "message"), [
    ({"start": 4}, "after the video ends"),
    ({"trim_in": 5}, "past the end of the file"),
    ({"start": 3, "fade_in": 1, "fade_out": 1}, "fades are longer"),
])
def test_impossible_audio_timing_is_refused(changes, message):
    tl = timeline(audio_tracks=[track("m", **changes)])
    with pytest.raises(RenderError, match=message):
        compiler.compile_render(tl, media_for(tl, 5), "o.mp4")


def test_measuring_pass_builds_the_same_mix_as_the_render():
    tl = load(ROOT / "templates" / "travel_cinematic_broll.json")
    media = media_for(tl)

    def mix(args):  # the input numbers differ, because the first pass has no pictures
        return [re.sub(r"^\[\d+:a\]", "", c) for c in graph(args).split(";\n") if re.match(r"\[(a\d|\d+:a)|anullsrc", c)]

    assert mix(compiler.compile_measure(tl, media)) == mix(compiler.compile_render(tl, media, "o.mp4"))


def test_bitrate_limit_and_keyframes():
    tl = timeline(canvas={"fps": 60}, export_preset={"max_bitrate_kbps": 16000, "gop_seconds": 0.5})
    args = " ".join(compiler.compile_render(tl, {}, "o.mp4"))
    assert "-maxrate 16000k -bufsize 32000k" in args and "-r 60 -g 30 " in args


def test_loudness_report_is_read_from_the_end_of_stderr():
    from clipforge.render import parse_loudness
    report = {"input_i": "-19.59", "normalization_type": "linear"}
    assert parse_loudness("size=N/A {odd}\n[Parsed_loudnorm_9 @ 0x1] \n" + json.dumps(report, indent=1) + "\n") == report


def test_trimmed_clip_that_would_have_to_loop_is_refused_with_advice():
    """FFmpeg would loop from the start of the file and show the part that trim_in skips."""
    tl = timeline(scenes=[{"id": "a", "type": "video", "src": "v.mp4", "duration": 3, "trim_in": 1}])
    long_enough, short, unknown = ({"v.mp4": Media(Path("/v.mp4"), d)} for d in (4, 3, None))
    assert "-stream_loop" not in compiler.compile_render(tl, long_enough, "out.mp4")
    for media in (short, unknown):
        with pytest.raises(RenderError, match="scene 'a'.*loop_if_short to false"):
            compiler.compile_render(tl, media, "out.mp4")


def test_a_measured_loudness_above_zero_is_lowered_first():
    measured = {"input_i": "19.15", "input_tp": "20.00", "input_lra": "1.00", "input_thresh": "9.15", "target_offset": "0.10"}
    assert compiler.loudnorm(timeline(), measured) == (
        "volume=-19.15dB,loudnorm=I=-14:TP=-1.5:LRA=11:measured_I=0:measured_TP=0.85:measured_LRA=1"
        ":measured_thresh=-10:offset=0.1:linear=true")
    assert compiler.loudnorm(timeline(), measured | {"input_i": "-9"}).startswith("loudnorm=I=-14:TP=-1.5:LRA=11:measured_I=-9:")
