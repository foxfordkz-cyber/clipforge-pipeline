"""The subtitle file: timing, line breaks and escaping, without running FFmpeg."""
import re
from pathlib import Path

import pytest

from clipforge import captions
from clipforge.timeline.models import SubtitleStyle, Timeline

ROOT = Path(__file__).parent.parent
JOINER = "\u2060"


def events(tl: Timeline) -> list[dict]:
    names = ("layer", "start", "end", "style", "name", "l", "r", "v", "effect", "text")
    lines = [line for line in captions.build_ass(tl).splitlines() if line.startswith("Dialogue: ")]
    return [dict(zip(names, line.removeprefix("Dialogue: ").split(",", 9))) for line in lines]


def cs(stamp: str) -> int:
    h, m, s = stamp.split(":")
    return round((int(h) * 3600 + int(m) * 60 + float(s)) * 100)


def captioned(mode: str, texts: list[str], step: float = 0.337, start: float = 0.1, **style) -> Timeline:
    words = [{"text": t, "start": start + i * step, "end": start + (i + 0.9) * step} for i, t in enumerate(texts)]
    end = start + len(texts) * step
    return Timeline.model_validate({
        "project": {"id": "t", "title": "t"}, "scenes": [{"id": "a", "type": "color", "duration": end + 1}],
        "subtitles": {"mode": mode, "style": style, "segments": [{"start": start, "end": end, "words": words}]}})


def called_out(**callout) -> Timeline:
    return Timeline.model_validate({
        "project": {"id": "t", "title": "t"},
        "scenes": [{"id": "a", "type": "color", "duration": 2}, {"id": "b", "type": "color", "duration": 2,
                                                                "callouts": [callout]}]})


def test_the_examples_in_the_spec_are_what_the_compiler_emits():
    spec = (ROOT / "TIMELINE_SPEC.md").read_text(encoding="utf-8")
    timelines = [Timeline.model_validate_json((ROOT / "templates" / name).read_bytes())
                 for name in ("stress_test_edge_cases.json", "educational_explainer.json")]
    emitted = "".join(map(captions.build_ass, [*timelines, called_out(text="x")])).splitlines()
    examples = re.findall(r"^(?:Dialogue|Style): .*$", spec, re.M)
    assert len(examples) >= 4
    assert [line for line in examples if line not in emitted] == []


@pytest.mark.parametrize(("text", "expected"), [
    ("{\\c&HFF&}red", f"\\{{\\{JOINER}c&HFF&\\}}red"),
    ("C:\\new\\path", f"C:\\{JOINER}new\\{JOINER}path"),
    ("a\r\nDialogue: 0,b", "a Dialogue: 0,b"),
    ("100% 'x' \"y\" ;:,[z]", "100% 'x' \"y\" ;:,[z]"),
    ("Қазақша, ёж", "Қазақша, ёж"),
    ("nul\x00tab\tend\n", "nul tab end"),
])
def test_escape(text, expected):
    assert captions.escape(text) == expected


@pytest.mark.parametrize("mode", ["karaoke_fill", "karaoke_sweep"])
def test_karaoke_marks_stay_within_5_ms_of_the_words(mode):
    tl = captioned(mode, ["la"] * 40, step=0.1234, max_chars_per_line=60, max_lines=3)
    (event,) = events(tl)
    now, words = cs(event["start"]), tl.subtitles.segments[0].words
    marks = [int(n) for n in re.findall(r"\\kf?(\d+)", event["text"])]
    assert len(marks) == len(words)
    for word, length in zip(words, marks):
        assert abs(now / 100 - word.start) <= 0.00501
        now += length


@pytest.mark.parametrize("mode", ["active_word", "word_pop"])
def test_one_event_per_word_and_no_gap_between_them(mode):
    tl = captioned(mode, "one two three four five six seven eight".split(), max_chars_per_line=9, max_lines=2)
    found = events(tl)
    assert len(found) == 8
    assert [e["end"] for e in found[:-1]] == [e["start"] for e in found[1:]]
    segment = tl.subtitles.segments[0]
    assert (cs(found[0]["start"]), cs(found[-1]["end"])) == (round(segment.start * 100), round(segment.end * 100))
    assert [re.search(r"\{\\1c&H00D4FF&[^}]*\}(\w+)", e["text"])[1] for e in found] == [w.text for w in segment.words]
    assert ("\\fscx112" in found[0]["text"]) == (mode == "word_pop")


def test_highlight_keeps_its_own_transparency():
    text = events(captioned("active_word", ["a"], highlight_color="#FFD40080"))[0]["text"]
    assert text == "{\\1c&H00D4FF&\\1a&H7F&}a{\\1c&HFFFFFF&\\1a&H00&\\fscx100\\fscy100}"


def test_long_words_are_broken_and_lines_stay_inside_the_limit():
    texts = ["supercalifragilisticexpialidocious-неразрывный-токен", "a-b", "x" * 40, "ok"]
    tl = captioned("static", texts, max_chars_per_line=12, max_lines=2)
    lines = [line for e in events(tl) for line in e["text"].split("\\N")]
    assert max(map(len, lines)) <= 12
    assert "".join(lines).replace("-", "").replace(" ", "") == "".join(texts).replace("-", "")


def test_uppercase_covers_kazakh_and_russian():
    assert events(captioned("static", ["әлем", "ёж", "қош"], uppercase=True))[0]["text"] == "ӘЛЕМ ЁЖ ҚОШ"


def test_words_with_nothing_to_draw_are_left_out():
    assert events(captioned("static", ["a", " \n", "b"]))[0]["text"] == "a b"


@pytest.mark.parametrize(("canvas", "zone", "alignment", "margins"), [
    (1080, "composite", 2, "120,192,672"), (1080, "tiktok", 8, "120,120,240"), (1080, "none", 5, "64,64,0"),
    (720, "composite", 2, "80,128,448"),
])
def test_margins_come_from_the_safe_zone(canvas, zone, alignment, margins):
    doc = captioned("static", ["a"], alignment=alignment).model_dump()
    doc["canvas"] = {"width": canvas, "height": canvas * 16 // 9, "safe_zone": zone}
    ass = captions.build_ass(Timeline.model_validate(doc))
    assert re.search(r"^Style: Caption,.*$", ass, re.M)[0].endswith(f",{alignment},{margins},1")


def test_callout_is_placed_in_time_and_space():
    (e,) = events(called_out(text="$ run {x}\nnext", start=0.5, end=1.5, anchor=7, x=10, y=20, monospace=True, font_size=30))
    assert (e["start"], e["end"], e["style"]) == ("0:00:02.50", "0:00:03.50", "Callout")
    assert e["text"] == "{\\an7\\q0\\pos(10,20)\\fnDejaVu Sans Mono\\fs30}$ run \\{x\\}\\Nnext"


def test_callout_without_an_end_stays_to_the_end_of_its_scene():
    (e,) = events(called_out(text="x"))
    assert (e["start"], e["end"]) == ("0:00:02.00", "0:00:04.00")


def test_disabled_captions_keep_the_callouts():
    doc = called_out(text="x").model_dump()
    doc["subtitles"] = {"enabled": False, "segments": [
        {"start": 0, "end": 1, "words": [{"text": "w", "start": 0, "end": 1}]}]}
    tl = Timeline.model_validate(doc)
    assert [e["style"] for e in events(tl)] == ["Callout"]
    assert captions.fonts(tl) == {captions.MONOSPACE}


def test_no_text_means_no_file():
    tl = Timeline.model_validate({"project": {"id": "t", "title": "t"},
                                  "scenes": [{"id": "a", "type": "color", "duration": 1}]})
    assert captions.build_ass(tl) is None and captions.fonts(tl) == set()


def test_default_callout_style_is_readable_on_any_picture():
    assert isinstance(captions.DEFAULT_CALLOUT_STYLE, SubtitleStyle) and captions.DEFAULT_CALLOUT_STYLE.box
