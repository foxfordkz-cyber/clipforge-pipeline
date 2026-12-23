"""The claims in TIMELINE_SPEC.md that do not need a renderer: validation rules and timing arithmetic."""
import copy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from clipforge.cli import main
from clipforge.timeline.models import Timeline, json_schema

ROOT = Path(__file__).parent.parent
SCHEMA = json.loads((ROOT / "schema" / "timeline-1.0.schema.json").read_text(encoding="utf-8"))
TEMPLATES = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in (ROOT / "templates").glob("*.json")}


def test_published_schema_is_generated_from_the_models():
    Draft202012Validator.check_schema(SCHEMA)
    assert SCHEMA == json_schema(), "run: clipforge schema schema/timeline-1.0.schema.json"


@pytest.mark.parametrize(("name", "seconds", "frames"), [
    ("stress_test_edge_cases", 10.7, 642),
    ("educational_explainer", 29.6, 888),
    ("tech_repo_demo", 21.9, 1314),
    ("travel_cinematic_broll", 31.2, 936),
    ("dark_folklore_story", 40.0, 1200),
])
def test_template_is_valid_and_has_the_documented_length(name, seconds, frames):
    assert list(Draft202012Validator(SCHEMA).iter_errors(TEMPLATES[name])) == []
    tl = Timeline.model_validate(TEMPLATES[name])
    assert tl.total_duration() == pytest.approx(seconds)
    assert tl.total_duration() * tl.canvas.fps == pytest.approx(frames)


def test_every_template_is_covered():
    assert len(TEMPLATES) == 5


def test_xfade_offsets_match_the_worked_example():
    tl = Timeline.model_validate(TEMPLATES["educational_explainer"])
    assert tl.xfade_offsets() == pytest.approx([2.8, 10.4, 18.0, 25.6])


def test_travel_scene_starts_fall_on_beats():
    tl = Timeline.model_validate(TEMPLATES["travel_cinematic_broll"])
    beats = [s * tl.beat_grid.bpm / 60 for s in tl.scene_starts()]
    assert beats == pytest.approx([0, 4, 8, 10, 12, 16, 24, 32, 34, 36, 40, 44])


def small() -> dict:
    """Three 2 s scenes, two 0.5 s fades: 5 s in total."""
    return {
        "project": {"id": "t", "title": "t"},
        "audio_tracks": [
            {"id": "vo", "role": "voiceover", "src": "vo.wav"},
            {"id": "bed", "role": "music", "src": "bed.wav", "ducking": {"under": ["vo"]}},
        ],
        "scenes": [{"id": i, "type": "image", "src": f"{i}.png", "duration": 2} for i in "abc"],
        "transitions": [
            {"from_scene": "a", "to_scene": "b", "type": "fade", "duration": 0.5},
            {"from_scene": "b", "to_scene": "c", "type": "fade", "duration": 0.5},
        ],
        "subtitles": {"segments": [
            {"start": 0, "end": 1, "words": [{"text": "one", "start": 0, "end": 1}]},
            {"start": 1, "end": 2, "words": [{"text": "two", "start": 1, "end": 2}]},
        ]},
    }


def test_small_timeline_is_valid():
    assert Timeline.model_validate(small()).total_duration() == pytest.approx(5)


def edit(path: str, value):
    def apply(doc):
        *parents, last = [int(k) if k.isdigit() else k for k in path.split(".")]
        for key in parents:
            doc = doc[key]
        doc[last] = value
    return apply


def words(start, end):
    return {"start": start, "end": end, "words": [{"text": "w", "start": start, "end": end}]}


@pytest.mark.parametrize(("change", "message"), [
    (edit("subtitles.segments.1", words(0.5, 2)), "sorted and non-overlapping"),
    (edit("subtitles.segments.1", words(4, 6)), "past the timeline end"),
    (edit("scenes.0.callouts", [{"text": "x", "end": 3}]), "callout runs past the scene"),
    (edit("transitions.0.to_scene", "c"), "scenes must be consecutive"),
    (edit("transitions.0.type", "cut"), "a cut must have duration 0"),
    (edit("scenes.1.duration", 1), "too short for its transitions"),
    (edit("scenes.0", {"id": "a", "type": "image", "src": "a.png", "duration_beats": 4}), "beat_grid is missing"),
    (edit("audio_tracks.1.ducking.under", ["nope"]), "unknown track 'nope'"),
    (edit("canvas", {"width": 1080, "height": 1280}), "9:16"),
    (edit("scenes.1.id", "a"), "scene ids must be unique"),
    (edit("scenes.0.src", "/etc/passwd"), "should match pattern"),
    (edit("scenes.0.src", "a/../../b.png"), "should match pattern"),
])
def test_invalid_timeline_is_rejected(change, message):
    doc = small()
    change(doc)
    with pytest.raises(ValidationError, match=message):
        Timeline.model_validate(doc)


@pytest.mark.parametrize("src", [
    "C:/Windows/win.ini", "C:\\Windows\\win.ini", "\\\\server\\share\\x.png", "\\x.png",
    "file:/etc/passwd", "http://169.254.169.254/latest", "concat:a.png|b.png", "a\n/../../b.png",
])
def test_asset_path_cannot_leave_the_asset_root_or_name_a_protocol(src):
    doc = small()
    doc["scenes"][0]["src"] = src
    assert list(Draft202012Validator(SCHEMA).iter_errors(doc)), "accepted by the JSON Schema"
    with pytest.raises(ValidationError, match="should match pattern"):
        Timeline.model_validate(doc)


def test_callout_without_an_end_must_still_start_inside_its_scene():
    doc = small()
    doc["scenes"][0]["callouts"] = [{"text": "x", "start": 99}]
    with pytest.raises(ValidationError, match="callout"):
        Timeline.model_validate(doc)


@pytest.mark.parametrize("position", [{"x": 5}, {"y": 5}])
def test_callout_position_needs_both_coordinates(position):
    doc = small()
    doc["scenes"][0]["callouts"] = [{"text": "x", **position}]
    with pytest.raises(ValidationError, match="both x and y"):
        Timeline.model_validate(doc)


@pytest.mark.parametrize("name", ["Inter,72,&H000000FF", "Inter\nDialogue: 0", "Inter\n"])
def test_font_name_cannot_add_fields_or_lines_to_the_subtitle_file(name):
    doc = small()
    doc["subtitles"]["style"] = {"font_family": name}
    assert list(Draft202012Validator(SCHEMA).iter_errors(doc)), "accepted by the JSON Schema"
    with pytest.raises(ValidationError, match="should match pattern"):
        Timeline.model_validate(doc)


def test_1080p60_needs_h264_level_4_2():
    doc = small() | {"canvas": {"fps": 60}, "export_preset": {"level": "4.1"}}
    with pytest.raises(ValidationError, match="level >= 4.2"):
        Timeline.model_validate(doc)


def test_cli_reports_each_file_and_fails_if_any_is_invalid(tmp_path, capsys):
    good, bad = small(), copy.deepcopy(small())
    bad["scenes"][1]["duration"] = 1
    (tmp_path / "good.json").write_text(json.dumps(good))
    assert main(["validate", str(tmp_path)]) == 0
    assert "3 scenes, 5.000 s, 150 frames at 30 fps" in capsys.readouterr().out

    (tmp_path / "bad.json").write_text(json.dumps(bad))
    assert main(["validate", str(tmp_path), str(tmp_path / "missing.json")]) == 1
    out = capsys.readouterr().out
    assert "scene 'b' (1.000s) is too short" in out and "missing.json" in out and "ok " in out
