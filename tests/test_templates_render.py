"""Render the five templates at full size with generated media. Slow: CI runs it as its own job with `-m slow`."""
import asyncio
from pathlib import Path

import pytest
from conftest import needs_ffmpeg
from ffmpeg_tools import Frame, ffmpeg, loudness, probe

from clipforge.render import render_timeline
from clipforge.timeline.models import Timeline

pytestmark = [pytest.mark.slow, needs_ffmpeg]
TEMPLATES = sorted((Path(__file__).parent.parent / "templates").glob("*.json"))
SIZES = {"landscape_4x3": "1600x1200", "square_1x1": "1080x1080", "tiny_portrait_360x640": "360x640",
         "ultra_tall_1x3": "1080x3240", "micro_portrait_a": "1080x1920", "micro_square_c": "1080x1080"}


def make_media(tl: Timeline, root: Path) -> None:
    for i, s in enumerate(s for s in tl.scenes if s.type != "color"):
        path = root / s.src
        path.parent.mkdir(parents=True, exist_ok=True)
        size = SIZES.get(path.stem, "1080x1920" if s.type == "image" else "1920x1080")
        source = f"testsrc2=s={size}:r=30:d={0.6 if '0p6s' in path.stem else 8},hue=h={i * 40}"
        ffmpeg("-f", "lavfi", "-i", source, *(["-frames:v", "1"] if s.type == "image" else ["-preset", "ultrafast"]), path)
    for a in tl.audio_tracks:
        if "DOES_NOT_EXIST" not in a.src:
            tone = ("0.3*sin(2*PI*300*t)*lt(mod(t,4),2.6)" if a.role == "voiceover" else
                    f"0.15*sin(2*PI*{110 if a.role == 'music' else 190}*t)")
            ffmpeg("-f", "lavfi", "-i", f"aevalsrc='{tone}':s=48000:d={4 if 'short' in a.src else 45}", root / a.src)


@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: p.stem)
def test_template_renders(tmp_path, path):
    tl = Timeline.model_validate_json(path.read_bytes())
    make_media(tl, tmp_path)
    warnings = []

    async def emit(event):
        if event["type"] == "warning":
            warnings.append(event["message"])

    out = asyncio.run(render_timeline(tl, tmp_path, tmp_path, emit, timeout_s=1500))
    info, total, fps = probe(out), tl.total_duration(), tl.canvas.fps
    assert (info["video"]["width"], info["video"]["height"]) == (1080, 1920)
    assert info["video"]["r_frame_rate"] == f"{fps}/1"
    assert int(info["video"]["nb_read_frames"]) == round(total * fps)
    assert float(info["format"]["duration"]) == pytest.approx(total, abs=1 / fps)
    assert loudness(out) == pytest.approx(tl.export_preset.loudness.integrated_lufs, abs=1)
    for s, start, length in zip(tl.scenes, tl.scene_starts(), tl.scene_durations()):
        if s.type != "color":
            assert Frame(out, start + length / 2).contrast() > 100, f"scene {s.id} looks empty"
    assert [w for w in warnings if "font" in w] == []
