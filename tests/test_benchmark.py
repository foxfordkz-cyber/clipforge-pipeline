"""The parts of benchmarks/ that need no FFmpeg."""
import compare_versions
import pytest
from render_benchmark import DEMO, markdown, timelines

from clipforge.compiler import Media, check_supported, compile_render, sound_of
from clipforge.timeline.models import Timeline

CASES = {name: Timeline.model_validate(doc) for name, doc in timelines().items()}


@pytest.mark.parametrize(("name", "seconds", "scenes"), [
    ("demo", 12.7, 4), ("15 s", 15, 4), ("30 s", 30, 8), ("60 s", 60, 16), ("30 s, veryfast", 30, 8),
    ("picture", 10, 1), ("picture, supersample 2", 10, 1), ("clip", 10, 1), ("colour", 10, 1)])
def test_case_has_the_length_its_name_promises_and_compiles(name, seconds, scenes):
    tl = CASES[name]
    assert (round(tl.total_duration() * tl.canvas.fps), len(tl.scenes)) == (round(seconds * tl.canvas.fps), scenes)
    check_supported(tl)
    media = {s.src: Media(DEMO / s.src, 16) for s in tl.scenes if hasattr(s, "src")}
    media |= {sound_of(a.src): Media(DEMO / a.src, 16) for a in tl.audio_tracks}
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


def test_every_comparison_case_is_a_valid_timeline_with_and_without_the_encoder_settings_of_the_picture_check():
    for name, doc in compare_versions.cases().items():
        plain = compare_versions.preset(compare_versions.without_grain(doc), **compare_versions.NEARLY_LOSSLESS)
        for tl in (Timeline.model_validate(doc), Timeline.model_validate(plain)):
            check_supported(tl)
        assert not any(s.fx and s.fx.grain for s in tl.scenes), name


def test_comparison_table_shows_the_change_of_the_medians():
    def runs(seconds, mib, buffer):
        return [{"wall_s": s, "peak_mib": mib, "bytes": 9_000_000, "lowest_buffer": buffer} for s in seconds]

    picture = {"ssim": 0.9991, "worst_frame": 0.98, "worst_at_s": 1.5, "frames": 30, "frames_wanted": 30,
               "frames_on_time": True}
    env = {"date": "2026-01-02", "commit": "0123456789", "runner": "r", "cpu": "c", "cpus": 4, "memory_gib": 15.6,
           "ffmpeg": "8", "run": None}
    table = compare_versions.markdown({"environment": env, "before": "abcdef0123", "failed_before": 2, "cases": {
        "x": {"before": runs((30, 10, 20), 1000, 0.3), "after": runs((16, 15, 11), 500, 0.2), "picture": picture,
              "sound": {"before": 700, "after": -1}}}})
    assert "| x | 20.0 (10.0–30.0) | 15.0 (11.0–16.0) | -25% | 1000 (1000–1000) | 500 (500–500) | 9.00 | 9.00 |" in table
    assert "| x | 0.9991 | 0.9800 at 1.5 s | 30 of 30 | yes |" in table
    assert "| x | 700 | OTHER LENGTH |" in table
    assert "| x | 0.30 | 0.20 |" in table
    assert "were repeated: 2." in table


def test_only_failed_renders_of_the_old_version_are_repeated(monkeypatch):
    results = iter([SystemExit("crash"), {"wall_s": 1}, *[SystemExit("crash")] * 5])

    def render(*_):
        result = next(results)
        if isinstance(result, SystemExit):
            raise result
        return result

    monkeypatch.setattr(compare_versions, "render", render)
    old = compare_versions.OldVersion("src")
    assert old.render("t.json", "o.mp4", "assets") == {"wall_s": 1} and old.failed == 1
    with pytest.raises(SystemExit, match="five times"):
        old.render("t.json", "o.mp4", "assets")


def test_buffer_level_falls_with_frames_that_are_larger_than_the_limit(monkeypatch):
    """1000 kbit/s at 10 fps brings 100,000 bits per frame. The buffer holds 2,000,000 and starts with 1,800,000."""
    monkeypatch.setattr(compare_versions, "output", lambda *_: "12500\n" * 10)
    assert compare_versions.lowest_buffer("v.mp4", 1000, 10) == 0.85
    monkeypatch.setattr(compare_versions, "output", lambda *_: "125000\n125000\n")
    assert compare_versions.lowest_buffer("v.mp4", 1000, 10) == -0.05
