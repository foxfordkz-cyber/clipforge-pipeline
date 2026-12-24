"""Long videos are rendered in parts. The result must be the video that one FFmpeg run would make."""
import asyncio
import os
import random
import re
import subprocess
from itertools import accumulate, pairwise
from pathlib import Path

import pytest
from compare_versions import lowest_buffer
from conftest import needs_ffmpeg
from ffmpeg_tools import Frame, clip, ffmpeg, frame_ssim, frame_times, level, near, picture, probe, sound
from test_render import BLUE, GREEN, RED, color, hexa, timeline
from test_runner import ffmpeg_running

from clipforge import compiler
from clipforge.compiler import Media
from clipforge.ffmpeg.runner import FFmpegError
from clipforge.queue.sqlite_queue import SQLiteQueue
from clipforge.render import render_job, render_timeline
from clipforge.timeline.models import Timeline
from clipforge.worker.loop import run_one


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


def test_a_short_video_with_many_pictures_and_clips_is_split_too():
    def pictures(n):
        return timeline([{"id": f"p{i}", "type": "image", "src": "p.png", "duration": 1} for i in range(n)] + [color("z", 1)])
    assert compiler.split(pictures(compiler.PART_FILES), 15) == [(0, 180)]
    assert compiler.split(pictures(compiler.PART_FILES + 2), 15) == [(0, 120), (120, 240)]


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


def test_buffer_level_between_parts():
    """1000 kbit/s at 30 fps bring 33,333 bits per frame into a buffer of 2,000,000."""
    limited = timeline([color("a", 1)], export_preset={"max_bitrate_kbps": 1000})
    assert compiler.buffer_after(limited, [0] * 3) == pytest.approx(0.95)
    assert compiler.buffer_after(limited, [0] * 30) == 1
    assert compiler.buffer_after(limited, [25_000] * 3) == pytest.approx(0.9 + 0.05 - 0.3)
    assert compiler.buffer_after(limited, [250_000], 0.5) == 0
    args = compiler.compile_part(limited, {}, (0, 30), "p.mp4", buffer=0.25)
    assert args[args.index("-rc_init_occupancy") + 1] == "500000"
    assert "-rc_init_occupancy" not in compiler.compile_part(limited, {}, (0, 30), "p.mp4")
    assert compiler.buffer_after(timeline([color("a", 1)]), [10**9]) == compiler.BUFFER_START


@needs_ffmpeg
def test_the_joined_file_keeps_the_bitrate_limit(tmp_path):
    """Strong grain needs more than the limit all the time, so no part leaves the buffer full for the next one."""
    tl = timeline([color("a", 8, GREEN, fx={"grain": 40})], export_preset={"preset": "veryfast", "max_bitrate_kbps": 6000})
    whole, parts, _ = render_both(tl, tmp_path, tmp_path, 2)
    one, joined = (lowest_buffer(path, 6000, 30) for path in (whole, parts))
    assert one < 0.7, "the limit has no effect here, so this test shows nothing"
    assert joined > min(0, one) - 0.03, f"one run: {one}, parts: {joined}"


@needs_ffmpeg
def test_a_slow_move_takes_every_step_that_the_upscaled_picture_allows(tmp_path):
    """The picture moves by 4 pixels of its upscaled copy, which has 3.2 for each pixel of the video."""
    ffmpeg("-f", "lavfi", "-i", "color=black:s=360x1280[l];color=white:s=360x1280[r];[l][r]hstack", "-frames:v", "1", tmp_path / "p.png")
    move = {"zoom_start": 1.25, "zoom_end": 1.25, "focus_end": {"x": 0.5 + 1 / 720, "y": 0.5}, "easing": "linear", "supersample": 4}
    tl = timeline([{"id": "a", "type": "image", "src": "p.png", "duration": 1, "motion": move}],
                  export_preset={"preset": "ultrafast", "crf": 1, "level": "5.1"})

    async def emit(event):
        pass

    out = asyncio.run(render_timeline(tl, tmp_path, tmp_path, emit))
    row = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(out), "-vf", "extractplanes=y,crop=20:1:350:640", "-f", "rawvideo", "-"],
                         check=True, capture_output=True).stdout
    light = [sum(row[i:i + 20]) for i in range(0, len(row), 20)]  # grows as the white half moves in
    one_step, steps = (235 - 16) / 3.2, [b - a for a, b in pairwise(light)]
    assert len(light) == 30 and light[-1] - light[0] == pytest.approx(4 * one_step, abs=20)
    assert max(steps) < 1.5 * one_step, steps


@needs_ffmpeg
@pytest.mark.parametrize("cuts", [False, True])
def test_a_part_has_exactly_its_frames_and_every_transition_is_in_its_place(tmp_path, cuts):
    """With time in microseconds, the rounding of these 23 transitions adds up to a frame too many. Later parts would be late."""
    rng = random.Random(7)
    lengths, overlaps = [rng.randint(16, 25) for _ in range(24)], [rng.randint(4, 7) for _ in range(23)]
    if cuts:
        overlaps[::3] = [0] * 8
    colours = [(GREEN, RED, BLUE)[i % 3] for i in range(24)]
    tl = timeline([color(f"s{i}", n / 30, rgb) for i, (n, rgb) in enumerate(zip(lengths, colours))],
                  transitions=[{"from_scene": f"s{i}", "to_scene": f"s{i + 1}", "type": "fade", "duration": n / 30}
                               for i, n in enumerate(overlaps) if n])
    frames = sum(lengths) - sum(overlaps)
    ffmpeg(*compiler.compile_part(tl, {}, (0, frames), "part.mp4"), cwd=tmp_path)
    pixels = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(tmp_path / "part.mp4"), "-vf", "crop=2:2:100:100,format=rgb24",
                             "-f", "rawvideo", "-"], check=True, capture_output=True).stdout
    shown = [tuple(pixels[i:i + 3]) for i in range(0, len(pixels), 12)]
    assert len(shown) == frames
    first_alone = [start + before for start, before in zip([0, *accumulate(n - o for n, o in zip(lengths, overlaps))], [0, *overlaps])]
    seen = {colours[i]: shown[first_alone[i]] for i in range(3)}  # each FFmpeg version decodes a colour a little differently
    assert all(near(rgb, wanted, 12) for wanted, rgb in seen.items()), seen
    for i, start in enumerate(first_alone):
        now, end, after = seen[colours[i]], start - [0, *overlaps][i] + lengths[i], [*overlaps, 0][i]
        assert all(near(rgb, now, 6) for rgb in shown[start:end - after]), f"scene {i} is not alone"
        if after:  # xfade starts with a frame of the old scene alone and ends with one that is almost the new scene
            following = seen[colours[i + 1]]
            assert not near(shown[end - after + 1], now, 6) and not near(shown[end - 1], following, 6), f"after scene {i}"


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


@needs_ffmpeg
def test_the_time_limit_counts_for_the_whole_render(tmp_path, monkeypatch):
    """Each part alone would finish in time."""
    slow = ["-re", "-f", "lavfi", "-i", "testsrc2=s=326x242:r=30:d=3", "-f", "null", "-"]
    waiting = iter([slow] * 4)
    monkeypatch.setattr(compiler, "compile_part", lambda *_, **__: next(waiting))

    async def emit(event):
        pass

    tl = timeline([color(f"s{i}", 1) for i in range(4)])
    with pytest.raises(FFmpegError, match="wall clock"):
        asyncio.run(render_timeline(tl, tmp_path, tmp_path, emit, timeout_s=6, part_seconds=1))
    assert not ffmpeg_running("testsrc2=s=326x242")


@needs_ffmpeg
def test_cancelling_during_a_later_part_ends_the_render(tmp_path, monkeypatch):
    quick = ["-f", "lavfi", "-i", "color=s=64x64:r=30:d=1", "-f", "null", "-"]
    endless = ["-re", "-f", "lavfi", "-i", "testsrc2=s=328x242:r=30", "-f", "null", "-"]
    asked = []
    monkeypatch.setattr(compiler, "compile_part", lambda *_, **__: asked.append(1) or (quick if len(asked) == 1 else endless))

    async def emit(event):
        pass

    async def run():
        tl = timeline([color(f"s{i}", 1) for i in range(3)])
        task = asyncio.create_task(render_timeline(tl, tmp_path, tmp_path, emit, part_seconds=1))
        for _ in range(100):
            await asyncio.sleep(0.2)
            if ffmpeg_running("testsrc2=s=328x242"):
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert len(asked) == 2 and not ffmpeg_running("testsrc2=s=328x242")


@needs_ffmpeg
def test_a_failed_later_part_publishes_nothing_and_the_next_attempt_starts_again(tmp_path, monkeypatch):
    split, compile_part, asked = compiler.split, compiler.compile_part, []

    def second_part_fails_once(tl, media, part, output, **rest):
        asked.append(output)
        args = compile_part(tl, media, part, output, **rest)
        return ["-f", "lavfi", "-i", "color=s=broken", "-f", "null", "-"] if len(asked) == 2 else args

    monkeypatch.setattr(compiler, "split", lambda tl, _: split(tl, 1))
    monkeypatch.setattr(compiler, "compile_part", second_part_fails_once)
    work, out = tmp_path / "work", tmp_path / "out"
    work.mkdir()
    out.mkdir()
    tl = timeline([color("a", 1, RED), color("b", 1, GREEN), color("c", 1, BLUE)])

    async def run():
        q = SQLiteQueue(str(tmp_path / "q.db"))
        job = await q.enqueue("key", {"timeline": tl.model_dump(mode="json"), "asset_root": str(tmp_path)})
        await run_one(q, render_job, str(work), str(out))
        first = await q.get(job.id)
        assert (first["state"], first["attempts"]) == ("queued", 1) and "broken" in first["error"]
        assert os.listdir(work) == os.listdir(out) == []
        q._tx(lambda con: con.execute("UPDATE jobs SET run_after=0"))
        await run_one(q, render_job, str(work), str(out))
        return await q.get(job.id)

    second = asyncio.run(run())
    assert (second["state"], second["attempts"]) == ("succeeded", 2), second["error"]
    assert asked == ["part0.mp4", "part1.mp4", "part0.mp4", "part1.mp4", "part2.mp4"]
    assert os.listdir(work) == [] and os.listdir(out) == ["key.mp4"]
    assert int(probe(out / "key.mp4")["video"]["nb_read_frames"]) == 90
    assert [near(Frame(out / "key.mp4", at).at(0.5, 0.5), rgb, 12) for at, rgb in ((0.5, RED), (1.5, GREEN), (2.5, BLUE))] == [True] * 3
