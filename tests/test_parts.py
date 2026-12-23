"""Long videos are rendered in parts. The result must be the video that one FFmpeg run would make."""
import asyncio
import random
import re
from pathlib import Path

import pytest
from conftest import needs_ffmpeg
from ffmpeg_tools import Frame, clip, ffmpeg, frame_ssim, frame_times, level, near, picture, probe, sound
from test_render import BLUE, GREEN, RED, color, hexa, timeline
from test_runner import ffmpeg_running

from clipforge import compiler
from clipforge import render as render_module
from clipforge.compiler import Media
from clipforge.ffmpeg.runner import FFmpegError
from clipforge.render import render_timeline
from clipforge.timeline.models import Timeline


def random_timeline(rng: random.Random) -> Timeline:
    scenes, transitions = [], []
    for i in range(rng.randint(1, 9)):
        kind = rng.choice(["image", "video", "color"])
        scenes.append({"id": f"s{i}", "type": kind, "duration": rng.choice([0.7, 1.3, 2.55, 4, 9.9, 23])}
                      | ({} if kind == "color" else {"src": f"{i}.x"}))
        if i and rng.random() < 0.6:
            transitions.append({"from_scene": f"s{i - 1}", "to_scene": f"s{i}", "duration": rng.choice([0.1, 0.3])})
    return timeline(scenes, fps=rng.choice([30, 60]), transitions=transitions)


def test_parts_cover_every_frame_once_and_never_cut_a_transition():
    rng, several = random.Random(1), 0
    for _ in range(200):
        tl = random_timeline(rng)
        fps, media = tl.canvas.fps, {s.src: Media(Path("/m"), 99) for s in tl.scenes if s.type != "color"}
        for seconds in (1, 3, 10):
            parts = compiler.split(tl, seconds)
            several += len(parts) > 1
            assert [parts[0][0], parts[-1][1]] == [0, round(tl.total_duration() * fps)]
            assert all(a < b for a, b in parts) and [b for _, b in parts[:-1]] == [a for a, _ in parts[1:]]
            for start, length in zip(tl.scene_starts()[1:], tl.transition_durations()):
                assert not [cut for cut, _ in parts if start * fps + 0.5 < cut < (start + length) * fps - 0.5]
            for part in parts:
                graph = compiler.compile_part(tl, media, part, "p.mp4")
                graph = graph[graph.index("-filter_complex") + 1]
                frames = [int(n) for n in re.findall(r"trim=end_frame=(\d+)", graph)]
                shared = [round(float(d) * fps) for d in re.findall(r"xfade=transition=fade:duration=([\d.]+)", graph)]
                assert min(frames) > 0 and sum(frames) - sum(shared) == part[1] - part[0]
    assert several > 300


def test_a_short_video_is_not_split_and_a_clip_is_never_cut_in_the_middle():
    assert compiler.split(timeline([color("a", 5), color("b", 5)]), 10) == [(0, 300)]
    assert compiler.split(timeline([{"id": "a", "type": "video", "src": "v.mp4", "duration": 60}]), 10) == [(0, 1800)]
    assert compiler.split(timeline([color("a", 40)]), 10) == [(0, 300), (300, 600), (600, 900), (900, 1200)]


def render_both(tl: Timeline, assets: Path, tmp_path: Path, seconds: float) -> tuple[Path, Path, list[dict]]:
    """The same timeline in one run and in parts, and the events of the second render."""
    events = []

    async def emit(event):
        events.append(event)

    outs = []
    for name, part_seconds in (("whole", 1e9), ("parts", seconds)):
        (tmp_path / name).mkdir()
        events.clear()
        outs.append(asyncio.run(render_timeline(tl, assets, tmp_path / name, emit, part_seconds=part_seconds)))
    assert len(list((tmp_path / "parts").glob("part*.mp4"))) == len(compiler.split(tl, seconds)) > 1
    return *outs, events


@needs_ffmpeg
@pytest.mark.parametrize("fps", [30, 60])
def test_parts_give_the_same_frames_as_one_run(tmp_path, fps):
    """Every kind of scene, moving pictures, a trimmed and a slowed clip, transitions, cuts and captions over the joints."""
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=720x1280", "-frames:v", "1", tmp_path / "p.png")
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=3", "-preset", "ultrafast", tmp_path / "v.mp4")
    sound(tmp_path / "a.wav", "0.2*sin(2*PI*440*t)", 3)
    move = {"zoom_start": 1, "zoom_end": 1.5, "focus_end": {"x": 0.7, "y": 0.4}, "supersample": 2}
    look = {"grade": {"contrast": 1.1, "saturation": 1.2}, "vignette": {}}
    scenes = [{"id": "a", "type": "image", "src": "p.png", "duration": 2.5, "motion": move, "fx": look},
              {"id": "b", "type": "video", "src": "v.mp4", "duration": 1.6, "speed": 0.8, "fit": "blur_pad"},
              {"id": "c", "type": "video", "src": "v.mp4", "duration": 1.2, "trim_in": 0.5, "loop_if_short": False},
              {"id": "d", "type": "image", "src": "p.png", "duration": 1.4, "motion": None, "fit": "contain"},
              color("e", 1.5, GREEN)]
    words = [{"text": f"w{i}", "start": i * 0.35, "end": i * 0.35 + 0.3} for i in range(20)]
    tl = timeline(scenes, fps=fps, export_preset={"preset": "ultrafast", "crf": 1, "level": "5.1"},
                  transitions=[{"from_scene": "a", "to_scene": "b", "type": "slideleft", "duration": 0.4},
                               {"from_scene": "b", "to_scene": "c", "type": "fade", "duration": 0.3},
                               {"from_scene": "d", "to_scene": "e", "type": "circleopen", "duration": 0.5}],
                  audio_tracks=[{"id": "m", "role": "music", "src": "a.wav", "loop": True}],
                  subtitles={"mode": "active_word", "segments": [{"start": 0, "end": 7, "words": words}]})
    whole, parts, events = render_both(tl, tmp_path, tmp_path, 1)

    frames = round(tl.total_duration() * fps)
    values = frame_ssim(parts, whole)
    assert len(values) == frames
    assert min(values) > 0.985, f"frame {values.index(min(values))} differs"
    assert frame_times(parts) == pytest.approx([i / fps for i in range(frames)], abs=1e-3)
    for path in (whole, parts):
        info = probe(path)
        assert info["video"]["r_frame_rate"] == f"{fps}/1" and int(info["video"]["nb_read_frames"]) == frames
        assert float(info["video"]["start_time"]) == float(info["audio"]["start_time"]) == 0
        assert float(info["audio"]["duration"]) == pytest.approx(tl.total_duration(), abs=1 / fps)
        assert (info["video"]["color_space"], info["video"]["color_range"]) == ("bt709", "tv")
    one, joined = ({k: v for k, v in probe(path)["video"].items() if k.startswith("color") or k in ("profile", "level", "pix_fmt")}
                   for path in (whole, parts))
    assert one == joined
    done = [e["fraction"] for e in events if e["type"] == "progress"]
    assert done == sorted(done) and done[-1] >= 0.95


@needs_ffmpeg
def test_sound_stays_in_step_with_the_picture_in_every_part(tmp_path):
    """The colour changes every second. A tone sounds exactly while the picture is green."""
    sound(tmp_path / "tone.wav", "0.3*sin(2*PI*1000*t)*lt(mod(t,2),1)", 12)
    tl = timeline([color(f"s{i}", 1, RED if i % 2 else GREEN) for i in range(12)],
                  audio_tracks=[{"id": "t", "role": "music", "src": "tone.wav"}])
    whole, parts, _ = render_both(tl, tmp_path, tmp_path, 3)
    for second in range(12):
        for at in (second + 0.05, second + 0.9):  # shortly after a change and shortly before the next one
            green = near(Frame(parts, at).at(0.5, 0.5), GREEN, 12)
            loud = level(parts, 1000, at, 0.05) > -40
            assert green == loud == (second % 2 == 0), f"at {at} s"


@needs_ffmpeg
def test_a_graded_picture_and_a_graded_clip_have_the_same_colours(tmp_path):
    """The picture is graded once, the clip frame by frame."""
    picture(tmp_path / "p.png", hexa(BLUE, "0x"))
    clip(tmp_path / "v.mp4", hexa(BLUE, "0x"))
    look = {"grade": {"brightness": 0.15, "contrast": 1.2, "saturation": 0.8}}
    kinds = [{"type": "image", "src": "p.png"}, {"type": "image", "src": "p.png", "motion": None},
             {"type": "image", "src": "p.png", "fit": "contain"}, {"type": "video", "src": "v.mp4"}]
    tl = timeline([{"id": f"s{i}", "duration": 0.4, "fx": look} | kind for i, kind in enumerate(kinds)])

    async def emit(event):
        pass

    out = asyncio.run(render_timeline(tl, tmp_path, tmp_path, emit))
    seen = [Frame(out, 0.4 * i + 0.2).at(0.5, 0.5) for i in range(len(kinds))]
    assert all(near(rgb, seen[-1], 8) for rgb in seen), seen
    assert not near(seen[0], BLUE, 8)


async def start_parts(tmp_path: Path, monkeypatch, commands: list[list[str]]) -> None:
    """Render a video whose parts are replaced by other FFmpeg commands."""
    waiting = iter(commands)
    monkeypatch.setattr(compiler, "compile_part", lambda *_, **__: next(waiting))
    tl = timeline([color(f"s{i}", 1) for i in range(len(commands))])

    async def emit(event):
        pass

    await render_timeline(tl, tmp_path, tmp_path, emit, part_seconds=1)


def endless(size: str) -> list[str]:
    return ["-re", "-f", "lavfi", "-i", f"testsrc2=s={size}:r=30", "-f", "null", "-"]


@needs_ffmpeg
def test_one_failed_part_stops_the_others(tmp_path, monkeypatch):
    with pytest.raises(FFmpegError, match="nonexistent"):
        asyncio.run(asyncio.wait_for(start_parts(tmp_path, monkeypatch, [
            endless("322x242"), ["-i", "/nonexistent.mp4", "-f", "null", "-"], endless("322x244")]), 60))
    assert not ffmpeg_running("testsrc2=s=322x24")


@needs_ffmpeg
def test_cancelling_a_render_stops_all_its_parts(tmp_path, monkeypatch):
    async def run():
        task = asyncio.create_task(start_parts(tmp_path, monkeypatch, [endless("324x242"), endless("324x244")]))
        for _ in range(100):
            await asyncio.sleep(0.2)
            if ffmpeg_running("testsrc2=s=324x242") and ffmpeg_running("testsrc2=s=324x244"):
                break
        else:
            pytest.fail("the parts did not run at the same time")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert not ffmpeg_running("testsrc2=s=324x24")


@needs_ffmpeg
def test_the_time_limit_counts_for_the_whole_render(tmp_path, monkeypatch):
    """Each part alone would finish in time."""
    monkeypatch.setattr(render_module, "PROCESSES", 1)
    slow = ["-re", "-f", "lavfi", "-i", "testsrc2=s=326x242:r=30:d=3", "-f", "null", "-"]
    waiting = iter([slow] * 4)
    monkeypatch.setattr(compiler, "compile_part", lambda *_, **__: next(waiting))

    async def emit(event):
        pass

    tl = timeline([color(f"s{i}", 1) for i in range(4)])
    with pytest.raises(FFmpegError, match="wall clock"):
        asyncio.run(render_timeline(tl, tmp_path, tmp_path, emit, timeout_s=6, part_seconds=1))
    assert not ffmpeg_running("testsrc2=s=326x242")
