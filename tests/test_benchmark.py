"""The parts of benchmarks/render_benchmark.py that need no FFmpeg."""
import pytest
from render_benchmark import DEMO, markdown, timelines

from clipforge.compiler import Media, check_supported, compile_render
from clipforge.timeline.models import Timeline

CASES = {name: Timeline.model_validate(doc) for name, doc in timelines().items()}


@pytest.mark.parametrize(("name", "seconds", "scenes"), [
    ("demo", 12.7, 4), ("15 s", 15, 4), ("30 s", 30, 8), ("60 s", 60, 16), ("30 s, veryfast", 30, 8),
    ("picture", 10, 1), ("picture, supersample 2", 10, 1), ("clip", 10, 1), ("colour", 10, 1)])
def test_case_has_the_length_its_name_promises_and_compiles(name, seconds, scenes):
    tl = CASES[name]
    assert (round(tl.total_duration() * tl.canvas.fps), len(tl.scenes)) == (round(seconds * tl.canvas.fps), scenes)
    check_supported(tl)
    media = {item.src: Media(DEMO / item.src, 16) for item in [*tl.scenes, *tl.audio_tracks] if hasattr(item, "src")}
    assert compile_render(tl, media, "out.mp4", captions=bool(tl.subtitles))[-1] == "out.mp4"


def test_captions_and_sound_run_to_the_end_of_the_long_case():
    tl = CASES["60 s"]
    assert len(tl.subtitles.segments) == 4 * len(CASES["demo"].subtitles.segments)
    assert 50 < tl.subtitles.segments[-1].end < 60
    assert all(track.loop for track in tl.audio_tracks)


def test_the_two_preset_cases_differ_only_in_the_preset():
    slow, fast = (CASES[n].model_dump() for n in ("30 s", "30 s, veryfast"))
    assert (slow["export_preset"].pop("preset"), fast["export_preset"].pop("preset")) == ("medium", "veryfast")
    assert slow == fast


def test_the_supersample_case_changes_only_that():
    four, two = CASES["picture"].model_dump(), CASES["picture, supersample 2"].model_dump()
    assert (four["scenes"][0]["motion"].pop("supersample"), two["scenes"][0]["motion"].pop("supersample")) == (4, 2)
    assert four == two


def test_table_shows_the_median_with_the_lowest_and_highest_run():
    runs = [{"wall_s": w, "cpu_s": 2 * w, "peak_mib": 100, "bytes": 5_000_000} for w in (30, 10, 20)]
    case = {"seconds": 10, "scenes": 4, "preset": "medium", "runs": runs, "loudness_pass_s": [1, 2, 3]}
    env = {"date": "2026-01-02", "commit": "0123456789", "runner": "r", "cpu": "c", "cpus": 4, "memory_gib": 15.6,
           "ffmpeg": "8", "run": None}
    table = markdown({"environment": env, "cases": {"x": case}, "ssim": {}})
    assert "| x | 10 | 4 | 20.0 (10.0–30.0) | 0.50× | 2.00 (1.00–3.00) | 2.0 | 100 (100–100) | 5.00 |" in table
    assert "Median of 3 runs" in table
