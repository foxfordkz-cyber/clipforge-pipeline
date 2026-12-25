"""Real renders, checked by decoding the result. The pictures are plain colours, so every frame has a known answer."""
import asyncio
import json
import os
from pathlib import Path

import pytest
from conftest import REQUIRED, needs_ffmpeg, posix_only
from ffmpeg_tools import Frame, clip, ffmpeg, level, loudness, near, picture, probe, sound

from clipforge import compiler
from clipforge import render as render_module
from clipforge.cli import main
from clipforge.compiler import Media, RenderError
from clipforge.queue.sqlite_queue import SQLiteQueue
from clipforge.render import find_media, font_warnings, render_job, render_timeline
from clipforge.timeline.models import XFADE_TRANSITIONS, Timeline
from clipforge.worker.loop import run_one

RED, GREEN, BLUE, ORANGE = (200, 50, 50), (50, 160, 80), (40, 60, 180), (220, 140, 30)
MONO = "DejaVu Sans Mono"


def hexa(color: tuple, prefix: str = "#") -> str:
    return prefix + "".join(f"{c:02X}" for c in color)


def timeline(scenes: list[dict], fps: int = 30, **rest) -> Timeline:
    canvas = {"width": 720, "height": 1280, "fps": fps, "background_color": hexa(ORANGE)}
    return Timeline.model_validate({"project": {"id": "t", "title": "t"}, "canvas": canvas, "scenes": scenes,
                                    "export_preset": {"preset": "ultrafast"}} | rest)


def color(name: str, seconds: float, rgb: tuple = (0, 0, 0), **rest) -> dict:
    return {"id": name, "type": "color", "color": hexa(rgb), "duration": seconds} | rest


def render(tl: Timeline, assets: Path, work: Path) -> tuple[Path, list[dict]]:
    events = []

    async def emit(event):
        events.append(event)

    work.mkdir(exist_ok=True)
    return asyncio.run(render_timeline(tl, assets, work, emit)), events


@needs_ffmpeg
@pytest.mark.parametrize("fps", [30, 60])
def test_picture_clip_and_colour_in_order_with_exact_length_and_sound(tmp_path, fps):
    picture(tmp_path / "red.png", hexa(RED, "0x"))
    clip(tmp_path / "green.mp4", hexa(GREEN, "0x"), seconds=0.4)  # shorter than its scene: it loops
    sound(tmp_path / "voice.wav", "0.3*sin(2*PI*900*t)", 1)
    sound(tmp_path / "bed.wav", "0.2*sin(2*PI*220*t)", 0.5)
    tl = timeline(
        [{"id": "a", "type": "image", "src": "red.png", "duration": 1.5, "motion": {"supersample": 2}},
         {"id": "b", "type": "video", "src": "green.mp4", "duration": 1.5},
         color("c", 1, BLUE)],
        fps=fps,
        transitions=[{"from_scene": "a", "to_scene": "b", "type": "fade", "duration": 0.5}],
        audio_tracks=[{"id": "vo", "role": "voiceover", "src": "voice.wav", "start": 0.5},
                      {"id": "bed", "role": "music", "src": "bed.wav", "loop": True, "fade_out": 0.5,
                       "ducking": {"under": ["vo"]}}])
    out, events = render(tl, tmp_path, tmp_path / "work")

    info = probe(out)
    v, a = info["video"], info["audio"]
    assert (v["codec_name"], v["width"], v["height"], v["pix_fmt"]) == ("h264", 720, 1280, "yuv420p")
    assert (v["r_frame_rate"], v["avg_frame_rate"]) == (f"{fps}/1", f"{fps}/1")
    assert int(v["nb_read_frames"]) == 3.5 * fps
    assert float(info["format"]["duration"]) == pytest.approx(3.5, abs=1 / fps)
    assert (a["codec_name"], a["sample_rate"], a["channels"]) == ("aac", "48000", 2)
    assert float(a["duration"]) == pytest.approx(3.5, abs=1 / fps)

    assert near(Frame(out, 0.5).at(0.5, 0.5), RED)
    assert near(Frame(out, 1.25).at(0.5, 0.5), tuple((r + g) // 2 for r, g in zip(RED, GREEN)), 20)  # mid fade
    assert near(Frame(out, 2.3).at(0.5, 0.5), GREEN)
    assert near(Frame(out, 3.4).at(0.5, 0.5), BLUE)
    stages = [e["stage"] for e in events if e["type"] == "stage"]
    assert stages == ["loudness_measure", "render"]
    assert [e for e in events if e["type"] == "progress"][-1]["fraction"] >= 0.95


@needs_ffmpeg
def test_fit_modes(tmp_path):
    picture(tmp_path / "wide.png", hexa(GREEN, "0x"), "640x360")
    clip(tmp_path / "wide.mp4", hexa(GREEN, "0x"))
    scenes = [{"id": f"{kind}-{fit.replace('_', '-')}-{i}", "type": kind, "src": src, "fit": fit, "duration": 0.4} | more
              for i, (kind, src, more) in enumerate([
                  ("image", "wide.png", {"motion": None}),
                  ("image", "wide.png", {"motion": {"zoom_end": 1.0, "supersample": 2}}),
                  ("video", "wide.mp4", {})])
              for fit in ("cover", "contain", "blur_pad")]
    out, _ = render(timeline(scenes), tmp_path, tmp_path / "work")
    assert int(probe(out)["video"]["nb_read_frames"]) == 9 * 12
    for i, scene in enumerate(scenes):
        frame = Frame(out, 0.4 * i + 0.2)
        corner = frame.at(0.02, 0.02)
        assert near(frame.at(0.5, 0.5), GREEN), scene["id"]
        if scene["fit"] == "cover":
            assert near(corner, GREEN), scene["id"]
        elif scene["fit"] == "contain":
            assert near(corner, ORANGE), scene["id"]
        else:  # a darker, blurred copy of the picture
            assert not near(corner, ORANGE, 40) and corner[1] > corner[0] and corner[1] < GREEN[1], scene["id"]


@needs_ffmpeg
def test_ken_burns_moves_towards_its_focus(tmp_path):
    from ffmpeg_tools import ffmpeg
    ffmpeg("-f", "lavfi", "-i", f"color=c={hexa(RED, '0x')}:s=360x640,format=rgb24,"
           f"drawbox=x=0:y=0:w=360:h=320:color={hexa(BLUE, '0x')}:t=fill", "-frames:v", "1", tmp_path / "halves.png")
    out, _ = render(timeline([{"id": "a", "type": "image", "src": "halves.png", "duration": 1, "motion": {
        "zoom_start": 2, "zoom_end": 2, "focus_start": {"y": 0}, "focus_end": {"y": 1}, "easing": "linear"}}]),
        tmp_path, tmp_path / "work")
    first, last = Frame(out, 0), Frame(out, 0.96)
    assert near(first.at(0.5, 0.1), BLUE) and near(first.at(0.5, 0.9), BLUE)
    assert near(last.at(0.5, 0.1), RED) and near(last.at(0.5, 0.9), RED)


@needs_ffmpeg
def test_short_clip_can_freeze_and_a_clip_can_be_trimmed_and_sped_up(tmp_path):
    clip(tmp_path / "r.mp4", hexa(RED, "0x"), 1)
    clip(tmp_path / "g.mp4", hexa(GREEN, "0x"), 1)
    ffmpeg("-i", tmp_path / "r.mp4", "-i", tmp_path / "g.mp4", "-filter_complex", "[0:v][1:v]concat=n=2",
           "-c:v", "libx264", "-preset", "ultrafast", tmp_path / "rg.mp4")  # 1 s red, then 1 s green
    out, _ = render(timeline([
        {"id": "freeze", "type": "video", "src": "rg.mp4", "duration": 3, "loop_if_short": False},
        {"id": "loop", "type": "video", "src": "rg.mp4", "duration": 3},
        {"id": "trim", "type": "video", "src": "rg.mp4", "duration": 0.5, "trim_in": 1.5},
        {"id": "fast", "type": "video", "src": "rg.mp4", "duration": 1, "speed": 2},
    ]), tmp_path, tmp_path / "work")
    seen = [(0.5, RED), (1.5, GREEN), (2.8, GREEN), (3.5, RED), (5.5, RED), (6.2, GREEN), (6.45, GREEN), (6.7, RED), (7.3, GREEN)]
    assert [near(Frame(out, t).at(0.5, 0.5), rgb, 12) for t, rgb in seen] == [True] * len(seen)
    assert int(probe(out)["video"]["nb_read_frames"]) == 7.5 * 30


def clip_with_longer_sound(path: Path) -> None:
    """0.4 s of red pictures and 2 s of sound. An .mkv says only how long the whole file is."""
    ffmpeg("-f", "lavfi", "-i", "color=red:s=640x360:r=25:d=0.4", "-f", "lavfi", "-i", "sine=d=2",
           "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", path)


@needs_ffmpeg
def test_a_clip_trimmed_behind_its_last_picture_is_refused(tmp_path):
    clip_with_longer_sound(tmp_path / "v.mp4")
    scene = {"id": "b", "type": "video", "src": "v.mp4", "duration": 0.5, "loop_if_short": False}
    with pytest.raises(RenderError, match=r"scene 'b': trim_in is past the end of v.mp4 \(0.4 s\)"):
        find_media(timeline([color("a", 0.5), scene | {"trim_in": 1.2}]), tmp_path)
    out, _ = render(timeline([color("a", 0.5), scene | {"trim_in": 0.2}]), tmp_path, tmp_path / "work")
    assert int(probe(out)["video"]["nb_read_frames"]) == 30 and near(Frame(out, 0.9).at(0.5, 0.5), (255, 0, 0), 12)


@needs_ffmpeg
@pytest.mark.parametrize("split", [False, True])
def test_a_video_with_missing_frames_is_an_error_and_is_not_published(tmp_path, monkeypatch, split):
    clip_with_longer_sound(tmp_path / "v.mkv")
    if split:
        monkeypatch.setattr(compiler, "split", lambda tl, _: [(0, 15), (15, 30), (30, 45)])
    tl = timeline([color("a", 0.5), {"id": "b", "type": "video", "src": "v.mkv", "duration": 0.5, "trim_in": 1.2, "loop_if_short": False},
                   color("c", 0.5)])
    job, _ = run_job(tmp_path, tl.model_dump(mode="json"))
    assert (job["state"], job["attempts"]) == ("failed", 1)
    assert ("0 of 15 frames" if split else "30 of 45 frames") in job["error"]
    assert os.listdir(tmp_path / "out") == []


@needs_ffmpeg
def test_the_trimmed_head_of_a_sound_does_not_come_back_when_it_loops(tmp_path):
    sound(tmp_path / "two.wav", "0.3*sin(2*PI*if(lt(t,1),440,3000)*t)", 2)
    out, _ = render(timeline([color("a", 3)], audio_tracks=[{"id": "m", "role": "music", "src": "two.wav", "loop": True, "trim_in": 1}]),
                    tmp_path, tmp_path / "work")
    assert [level(out, 440, t, 0.6) < level(out, 3000, t, 0.6) - 20 for t in (0.2, 1.2, 2.2)] == [True] * 3


@needs_ffmpeg
def test_every_transition_name_is_known_to_ffmpeg(tmp_path):
    names = [*XFADE_TRANSITIONS, "cut"]
    scenes = [color(f"s{i}", 0.6, RED if i % 2 else BLUE) for i in range(len(names) + 1)]
    tl = timeline(scenes, transitions=[
        {"from_scene": f"s{i}", "to_scene": f"s{i + 1}", "type": name, "duration": 0 if name == "cut" else 0.2}
        for i, name in enumerate(names)])
    out, _ = render(tl, tmp_path, tmp_path / "work")
    assert int(probe(out)["video"]["nb_read_frames"]) == round(tl.total_duration() * 30)
    assert near(Frame(out, tl.total_duration() - 0.1).at(0.5, 0.5), BLUE)


@needs_ffmpeg
def test_effects_change_the_picture(tmp_path):
    grey = (120, 120, 120)
    out, _ = render(timeline([
        color("plain", 0.4, grey),
        color("dark", 0.4, grey, fx={"grade": {"brightness": -0.2}}),
        color("vignette", 0.4, grey, fx={"vignette": {"angle": 0.9}}),
        color("grain", 0.4, grey, fx={"grain": 40}),
    ]), tmp_path, tmp_path / "work")
    plain, dark, vignette, grain = (Frame(out, 0.4 * i + 0.2) for i in range(4))
    assert plain.contrast() < 10
    assert dark.at(0.5, 0.5)[0] < plain.at(0.5, 0.5)[0] - 30
    assert vignette.at(0.02, 0.02)[0] < vignette.at(0.5, 0.5)[0] - 30
    assert grain.contrast() > 50


# --------------------------------------------------------------------------- text


def white(r, g, b):
    return min(r, g, b) > 170


def yellow(r, g, b):
    return r > 170 and g > 130 and b < 90


@needs_ffmpeg
def test_caption_shows_only_in_its_time_and_inside_the_safe_zone(tmp_path):
    out, _ = render(timeline([color("a", 2)], subtitles={"mode": "static", "segments": [
        {"start": 0.5, "end": 1.5, "words": [{"text": "Сәлем, әлем!", "start": 0.5, "end": 1.5}]}]}),
        tmp_path, tmp_path / "work")
    assert Frame(out, 0.2).box(white) is None and Frame(out, 1.8).box(white) is None
    left, top, right, bottom = Frame(out, 1).box(white)
    assert left >= 80 and right <= 720 - 128 and 700 < top < bottom <= 1280 - 448


@needs_ffmpeg
@pytest.mark.parametrize("mode", ["karaoke_fill", "karaoke_sweep", "active_word", "word_pop"])
def test_highlight_follows_the_words(tmp_path, mode):
    words = [{"text": t, "start": i, "end": i + 0.9} for i, t in enumerate(("one", "two"))]
    out, _ = render(timeline([color("a", 2)], subtitles={
        "mode": mode, "segments": [{"start": 0, "end": 2, "words": words}]}), tmp_path, tmp_path / "work")
    first, second = Frame(out, 0.8).box(yellow), Frame(out, 1.85).box(yellow)
    assert first[2] < second[2], "the highlight reaches the second word"
    if mode in ("active_word", "word_pop"):
        assert first[2] < second[0], "and leaves the first one"
    else:
        assert abs(first[0] - second[0]) < 4, "and stays on the first one"


HOSTILE = [
    "{\\c&H0000FF&}", "{json}", "C:\\new\\path", "a\\Nb\\hc", "%{pts}100%d", "'\";:,[out]=",
    "\\", "}{", "$(rm) `x` <b>", "ӘҒҚҢӨҰҮҺІ", "ёЁъэЖ",
]


@needs_ffmpeg
@pytest.mark.skipif(bool(font_warnings({MONO})) and (os.name == "nt" or not REQUIRED), reason=f"needs the font {MONO}")
def test_text_is_drawn_letter_by_letter_and_never_interpreted(tmp_path):
    """In a monospace font the width of a line tells how many characters were drawn."""
    texts = [t for s in HOSTILE for t in (s, "x" * len(s))]  # each one next to a harmless text of the same length
    out, _ = render(timeline([
        color(f"s{i}", 0.2, callouts=[{"text": f"H{t}H", "anchor": 5, "x": 360, "y": 600, "monospace": True, "font_size": 40}])
        for i, t in enumerate(texts)]), tmp_path, tmp_path / "work")
    boxes = [Frame(out, 0.2 * i + 0.1).box(lambda r, g, b: max(r, g, b) > 140) for i in range(len(texts))]
    whites = [Frame(out, 0.2 * i + 0.1).box(white) for i in range(len(texts))]
    for text, (left, top, right, bottom), harmless, seen in zip(HOSTILE, boxes[::2], boxes[1::2], whites[::2]):
        assert abs((right - left) - (harmless[2] - harmless[0])) <= 3, f"{text!r} lost or gained characters"
        assert bottom - top < 60, f"{text!r} was broken into lines"
        assert abs(seen[0] - left) <= 3 and abs(seen[2] - right) <= 3, f"{text!r} changed colour"


@needs_ffmpeg
def test_file_names_are_taken_literally(tmp_path):
    name = "кадр ә 'a%03d' [x];,=.png"
    picture(tmp_path / "папка" / name, hexa(RED, "0x"))
    out, _ = render(timeline([{"id": "a", "type": "image", "src": f"папка/{name}", "duration": 0.4}]),
                    tmp_path, tmp_path / "work")
    assert near(Frame(out, 0.2).at(0.5, 0.5), RED)


# --------------------------------------------------------------------------- sound


@needs_ffmpeg
def test_mix_reaches_the_target_loudness_and_music_ducks_under_the_voice(tmp_path):
    sound(tmp_path / "voice.wav", "if(lt(t,3),0.4*sin(2*PI*3000*t),0)", 6)
    sound(tmp_path / "bed.wav", "0.1*sin(2*PI*440*t)", 2)
    out, _ = render(timeline([color("a", 6)], audio_tracks=[
        {"id": "vo", "role": "voiceover", "src": "voice.wav"},
        {"id": "bed", "role": "music", "src": "bed.wav", "loop": True, "ducking": {"under": ["vo"]}}]),
        tmp_path, tmp_path / "work")
    assert loudness(out) == pytest.approx(-14, abs=1)
    assert level(out, 440, 1, 1) < level(out, 440, 4.5, 1) - 6


@needs_ffmpeg
def test_a_mix_above_full_scale_reaches_the_target_loudness_too(tmp_path):
    """loudnorm accepts no measured loudness above 0 LUFS."""
    sound(tmp_path / "loud.wav", "0.9*sin(2*PI*1000*t)", 4)
    track = {"id": "m", "role": "music", "src": "loud.wav", "gain_db": 20}
    out, _ = render(timeline([color("a", 4)], audio_tracks=[track]), tmp_path, tmp_path / "work")
    assert loudness(out) == pytest.approx(-14, abs=1)


@needs_ffmpeg
def test_a_clip_can_also_be_the_file_of_a_sound_track(tmp_path):
    clip(tmp_path / "mute.mp4", hexa(RED, "0x"), 1)
    clip_with_longer_sound(tmp_path / "v.mp4")
    for src, rgb, heard, warned in (("mute.mp4", RED, False, 1), ("v.mp4", (255, 0, 0), True, 0)):
        tl = timeline([{"id": "a", "type": "video", "src": src, "duration": 1.5}],
                      audio_tracks=[{"id": "own", "role": "music", "src": src, "required": False}])
        out, events = render(tl, tmp_path, tmp_path / f"work-{src}")
        assert near(Frame(out, 0.5).at(0.5, 0.5), rgb, 12)
        assert (level(out, 440, 1, 0.4) > -40) == heard, "the sound is longer than the pictures of the same file"
        assert len([e for e in events if e["type"] == "warning"]) == warned


@needs_ffmpeg
@pytest.mark.parametrize("tracks", [[], [{"id": "vo", "role": "voiceover", "src": "gone.wav", "required": False}]])
def test_video_without_sound_has_a_silent_track(tmp_path, tracks):
    out, events = render(timeline([color("a", 1, RED)], audio_tracks=tracks), tmp_path, tmp_path / "work")
    assert probe(out)["audio"]["codec_name"] == "aac"
    assert level(out, 440, 0, 1) < -80
    warnings = [e["message"] for e in events if e["type"] == "warning"]
    assert len(warnings) == len(tracks) and all("'vo' replaced by silence" in w and "gone.wav" in w for w in warnings)


# --------------------------------------------------------------------------- assets


def test_refusal_comes_before_any_ffmpeg_run(tmp_path, monkeypatch):
    """The loudness pass runs first, so a clip that is refused must not wait for it."""
    media = {"v.mp4": Media(tmp_path / "v.mp4", 2), compiler.sound_of("a.wav"): Media(tmp_path / "a.wav", 9)}
    monkeypatch.setattr(render_module.shutil, "which", lambda name: name)
    monkeypatch.setattr(render_module, "find_media", lambda tl, root: (media, []))
    started = []

    async def run_ffmpeg(args, **options):
        started.append(args)
        raise AssertionError("FFmpeg was started")

    monkeypatch.setattr(render_module, "run_ffmpeg", run_ffmpeg)
    tl = timeline([{"id": "a", "type": "video", "src": "v.mp4", "duration": 3, "trim_in": 1}],
                  audio_tracks=[{"id": "m", "role": "music", "src": "a.wav"}])
    with pytest.raises(RenderError, match="trim_in"):
        render(tl, tmp_path, tmp_path / "work")
    assert not started


def test_missing_file_is_named(tmp_path):
    tl = timeline([{"id": "a", "type": "image", "src": "nope.png", "duration": 1}])
    with pytest.raises(RenderError, match="nope.png not found"):
        find_media(tl, tmp_path)


@posix_only
def test_symbolic_link_out_of_the_asset_folder_is_refused(tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "secret.png").touch()
    (tmp_path / "assets" / "x.png").symlink_to(tmp_path / "secret.png")
    tl = timeline([{"id": "a", "type": "image", "src": "x.png", "duration": 1}])
    with pytest.raises(RenderError, match="outside the asset folder"):
        find_media(tl, tmp_path / "assets")


@needs_ffmpeg
def test_playlist_posing_as_a_clip_cannot_open_other_files(tmp_path):
    clip(tmp_path / "real.mp4", "red")
    (tmp_path / "clip.mp4").write_text("ffconcat version 1.0\nfile real.mp4\n")
    tl = timeline([{"id": "a", "type": "video", "src": "clip.mp4", "duration": 0.5}])
    with pytest.raises(RenderError, match="clip.mp4 cannot be read as video"):
        find_media(tl, tmp_path)


@needs_ffmpeg
def test_wrong_kind_of_file_and_trim_past_the_end_are_refused(tmp_path):
    sound(tmp_path / "a.wav", "0", 1)
    clip(tmp_path / "v.mp4", "red", 1)
    with pytest.raises(RenderError, match="no video stream"):
        find_media(timeline([{"id": "a", "type": "video", "src": "a.wav", "duration": 1}]), tmp_path)
    with pytest.raises(RenderError, match="trim_in is past the end"):
        find_media(timeline([{"id": "a", "type": "video", "src": "v.mp4", "duration": 1, "trim_in": 5}]), tmp_path)


@needs_ffmpeg
def test_tags_of_the_source_are_not_copied(tmp_path):
    clip(tmp_path / "v.mp4", "red", 1, extra=("-metadata", "title=private", "-metadata", "location=+51.1+071.4/"))
    assert "private" in json.dumps(probe(tmp_path / "v.mp4")["format"])
    out, _ = render(timeline([{"id": "a", "type": "video", "src": "v.mp4", "duration": 0.5}]),
                    tmp_path, tmp_path / "work")
    tags = json.dumps(probe(out)["format"])
    assert "private" not in tags and "51.1" not in tags


# --------------------------------------------------------------------------- command line and worker


@needs_ffmpeg
def test_command_line_renders_with_assets_next_to_the_timeline(tmp_path, capsys):
    picture(tmp_path / "in" / "red.png", hexa(RED, "0x"))
    tl = timeline([{"id": "a", "type": "image", "src": "red.png", "duration": 0.5, "motion": None}])
    (tmp_path / "in" / "t.json").write_text(tl.model_dump_json())
    out = tmp_path / "out.mp4"
    assert main(["render", str(tmp_path / "in" / "t.json"), "-o", str(out)]) == 0
    assert "720x1280, 0.500 s at 30 fps" in capsys.readouterr().out
    assert near(Frame(out, 0.2).at(0.5, 0.5), RED)


def test_command_line_errors_are_short_and_leave_no_file(tmp_path, capsys, monkeypatch):
    path, out = tmp_path / "t.json", tmp_path / "out.mp4"
    path.write_text(timeline([color("a", 1)], export_preset={"container": "mov"}).model_dump_json())
    assert main(["render", str(path), "-o", str(out)]) == 1
    assert "not supported by this renderer yet: export_preset.container 'mov'" in capsys.readouterr().err

    path.write_text(timeline([color("a", 1)]).model_dump_json())
    assert main(["render", str(path), "-o", str(tmp_path / "no" / "out.mp4")]) == 1
    assert "does not exist" in capsys.readouterr().err

    monkeypatch.setattr(render_module.shutil, "which", lambda name: None)
    assert main(["render", str(path), "-o", str(out)]) == 1
    assert "ffmpeg was not found" in capsys.readouterr().err
    assert not out.exists()


def run_job(tmp_path: Path, tl: dict) -> tuple[dict, list[dict]]:
    async def run():
        q = SQLiteQueue(str(tmp_path / "q.db"))
        (tmp_path / "out").mkdir()
        job = await q.enqueue("key", {"timeline": tl, "asset_root": str(tmp_path)})
        assert await run_one(q, render_job, str(tmp_path), str(tmp_path / "out"))
        return await q.get(job.id), [e for _, e in await q.events_after(job.id)]

    return asyncio.run(run())


@needs_ffmpeg
def test_worker_renders_a_real_timeline(tmp_path):
    picture(tmp_path / "red.png", hexa(RED, "0x"))
    sound(tmp_path / "tone.wav", "0.2*sin(2*PI*440*t)", 2)
    tl = timeline(
        [{"id": "a", "type": "image", "src": "red.png", "duration": 1}, color("b", 1, BLUE)],
        transitions=[{"from_scene": "a", "to_scene": "b", "type": "wipeleft", "duration": 0.5}],
        audio_tracks=[{"id": "tone", "role": "music", "src": "tone.wav"},
                      {"id": "vo", "role": "voiceover", "src": "gone.wav", "required": False}],
        subtitles={"segments": [{"start": 0, "end": 1, "words": [{"text": "hi", "start": 0, "end": 1}]}]})
    job, events = run_job(tmp_path, tl.model_dump(mode="json"))
    assert job["state"] == "succeeded", job["error"]
    out = Path(job["result"]["output"])
    assert out.name == "key.mp4" and os.listdir(out.parent) == ["key.mp4"]
    assert int(probe(out)["video"]["nb_read_frames"]) == 45 and "audio" in probe(out)
    assert near(Frame(out, 0.2).at(0.5, 0.2), RED) and near(Frame(out, 1.3).at(0.5, 0.2), BLUE)
    assert [e["type"] for e in events][:2] == ["state", "state"] and events[-1]["state"] == "succeeded"
    assert {"warning", "stage", "progress"} <= {e["type"] for e in events}


@pytest.mark.parametrize(("change", "message"), [
    ({"export_preset": {"video_codec": "libx265"}}, "libx265"),
    ({"scenes": []}, "scenes"),
])
def test_worker_does_not_retry_a_timeline_that_can_never_render(tmp_path, change, message):
    doc = timeline([color("a", 1)]).model_dump(mode="json") | change
    job, events = run_job(tmp_path, doc)
    assert (job["state"], job["attempts"]) == ("failed", 1)
    assert message in job["error"] and events[-1]["state"] == "failed"
