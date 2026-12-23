"""Captions and callouts -> one ASS subtitle file (TIMELINE_SPEC.md section 5.5). Pure.

This is the only place where text from the timeline meets a language that could interpret it: see `escape`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from clipforge.timeline.models import Callout, SubtitleSegment, SubtitleStyle, Timeline

# top, bottom, left, right in pixels at 1080x1920 (TIMELINE_SPEC.md section 4)
SAFE_ZONES_1080 = {
    "reels": (269, 672, 65, 65),
    "tiktok": (240, 660, 120, 120),
    "shorts": (288, 672, 48, 192),
    "composite": (288, 672, 120, 192),
    "none": (96, 96, 64, 64),
}
MONOSPACE = "DejaVu Sans Mono"
DEFAULT_CALLOUT_STYLE = SubtitleStyle(font_family=MONOSPACE, font_size=44, box=True, outline=10,
                                      outline_color="#000000D9", alignment=8)


@dataclass(frozen=True)
class Token:
    text: str
    start: float
    end: float


def escape(text: str) -> str:
    """Make text print as itself.

    '{' opens a block of commands, a backslash can start one, and a line break would start a new line of the
    file. A word joiner (invisible) after each backslash stops it from combining with the next letter.
    """
    text = re.sub(r"[\x00-\x20\x7f-\x9f]+", " ", text).strip()
    return text.replace("\\", "\\\u2060").replace("{", "\\{").replace("}", "\\}")


def _colour(color: str) -> tuple[str, str]:
    """'#RRGGBBAA' -> ('BBGGRR', 'AA'), where ASS counts alpha the other way round: 00 is opaque."""
    r, g, b, a = color[1:3], color[3:5], color[5:7], color[7:9] or "FF"
    return (b + g + r).upper(), f"{255 - int(a, 16):02X}"


def _time(cs: int) -> str:
    return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def _cs(t: float) -> int:
    return round(t * 100)


def _dialogue(start: int, end: int, style: str, text: str) -> list[str]:
    layer = 1 if style == "Callout" else 0
    return [f"Dialogue: {layer},{_time(start)},{_time(end)},{style},,0,0,0,,{text}"] if end > start else []


def _style(name: str, s: SubtitleStyle, tl: Timeline, karaoke: bool = False) -> str:
    top, bottom, left, right = (round(v * tl.canvas.width / 1080) for v in SAFE_ZONES_1080[tl.canvas.safe_zone])
    vertical = bottom if s.alignment <= 3 else top if s.alignment >= 7 else 0
    left, right, vertical = (default if own is None else own for own, default in
                             ((s.margin_l, left), (s.margin_r, right), (s.margin_v, vertical)))
    # ASS draws words that were already sung in the primary colour
    first, second = (s.highlight_color, s.primary_color) if karaoke else (s.primary_color, s.highlight_color)
    colours = ["&H{1}{0}".format(*_colour(c)) for c in (first, second, s.outline_color, s.shadow_color)]
    fields = [name, s.font_family, s.font_size, *colours, -int(s.bold), -int(s.italic), 0, 0, 100, 100,
              f"{s.letter_spacing:g}", 0, 3 if s.box else 1, f"{s.outline:g}", f"{s.shadow:g}", s.alignment,
              left, right, vertical, 1]
    return "Style: " + ",".join(map(str, fields))


# --------------------------------------------------------------------------- captions


def _pieces(text: str, limit: int) -> list[str]:
    """Break a word that is too long for a line: after its own hyphens, else anywhere with an added hyphen."""
    if len(text) <= limit:
        return [text]
    out: list[str] = []
    for part in re.findall(r"[^-]*-|[^-]+", text):
        if out and len(out[-1]) + len(part) <= limit:
            out[-1] += part
            continue
        while len(part) > limit:
            out.append(part[:limit - 1] + "-")
            part = part[limit - 1:]
        out.append(part)
    return out


def _tokens(seg: SubtitleSegment, style: SubtitleStyle) -> list[Token]:
    out = []
    for w in seg.words:
        text = " ".join(w.text.split())
        pieces = _pieces(text.upper() if style.uppercase else text, style.max_chars_per_line)
        t, size = w.start, sum(map(len, pieces))
        for p in pieces:
            if p:
                end = t + (w.end - w.start) * len(p) / size
                out.append(Token(p, t, end))
                t = end
    return out


def paginate(tokens: list[Token], max_chars: int, max_lines: int) -> list[list[list[Token]]]:
    """Fill lines greedily, then group the lines into pages."""
    lines: list[list[Token]] = []
    width = 0
    for t in tokens:
        if lines and width + 1 + len(t.text) <= max_chars:
            lines[-1].append(t)
            width += 1 + len(t.text)
        else:
            lines.append([t])
            width = len(t.text)
    return [lines[i:i + max_lines] for i in range(0, len(lines), max_lines)]


def _page(lines: list[list[Token]], show) -> str:
    """Join lines and words; `show(i, token)` renders the i-th word of the page."""
    i, out = 0, []
    for line in lines:
        out.append(" ".join(show(i + j, t) for j, t in enumerate(line)))
        i += len(line)
    return "\\N".join(out)


def _segment(seg: SubtitleSegment, style: SubtitleStyle, mode: str) -> list[str]:
    pages = paginate(_tokens(seg, style), style.max_chars_per_line, style.max_lines)
    starts = [seg.start if p == 0 else page[0][0].start for p, page in enumerate(pages)] + [seg.end]
    out: list[str] = []
    for p, page in enumerate(pages):
        words = [t for line in page for t in line]
        start, end = _cs(starts[p]), _cs(starts[p + 1])
        if mode == "static":
            out += _dialogue(start, end, "Caption", _page(page, lambda i, t: escape(t.text)))
        elif mode in ("karaoke_fill", "karaoke_sweep"):
            tag = "\\k" if mode == "karaoke_fill" else "\\kf"
            # Differences of rounded times, not rounded differences: the error of a long line stays under 5 ms.
            marks = [_cs(t.start) for t in words] + [_cs(words[-1].end)]
            lead = f"{{\\k{marks[0] - start}}}" if marks[0] > start else ""
            text = _page(page, lambda i, t: f"{{{tag}{marks[i + 1] - marks[i]}}}{escape(t.text)}")
            out += _dialogue(start, end, "Caption", lead + text)
        else:
            on, off = _highlight(style, pop=mode == "word_pop")
            marks = [start, *(_cs(t.start) for t in words[1:]), end]
            for active in range(len(words)):
                text = _page(page, lambda i, t: f"{on}{escape(t.text)}{off}" if i == active else escape(t.text))
                out += _dialogue(marks[active], marks[active + 1], "Caption", text)
    return out


def _highlight(style: SubtitleStyle, pop: bool) -> tuple[str, str]:
    (base, base_alpha), (hot, hot_alpha) = _colour(style.primary_color), _colour(style.highlight_color)
    on, off = f"\\1c&H{hot}&", f"\\1c&H{base}&"
    if hot_alpha != base_alpha:
        on, off = on + f"\\1a&H{hot_alpha}&", off + f"\\1a&H{base_alpha}&"
    if pop:
        on += f"\\fscx{style.pop_scale}\\fscy{style.pop_scale}"
    return f"{{{on}}}", f"{{{off}\\fscx100\\fscy100}}"


# --------------------------------------------------------------------------- callouts


def _callout_style(tl: Timeline) -> SubtitleStyle:
    return (tl.subtitles and tl.subtitles.callout_style) or DEFAULT_CALLOUT_STYLE


def _callout(c: Callout, scene_start: float, scene_length: float) -> list[str]:
    tags = f"\\an{c.anchor}\\q0"  # q0: wrap inside the margins, because nothing else breaks these lines
    if c.x is not None:
        tags += f"\\pos({c.x},{c.y})"
    if c.monospace:
        tags += f"\\fn{MONOSPACE}"
    if c.font_size:
        tags += f"\\fs{c.font_size}"
    text = "\\N".join(escape(line) for line in re.split(r"\r\n|\r|\n", c.text))
    end = scene_length if c.end is None else c.end
    return _dialogue(_cs(scene_start + c.start), _cs(scene_start + end), "Callout", f"{{{tags}}}{text}")


def fonts(tl: Timeline) -> set[str]:
    """The font families this timeline draws with."""
    out = set()
    if _captions_on(tl):
        out.add(tl.subtitles.style.font_family)
    for s in tl.scenes:
        for c in s.callouts:
            out.add(MONOSPACE if c.monospace else _callout_style(tl).font_family)
    return out


def _captions_on(tl: Timeline) -> bool:
    return bool(tl.subtitles and tl.subtitles.enabled and tl.subtitles.segments)


def build_ass(tl: Timeline) -> str | None:
    """The whole subtitle file, or None when the timeline has no text."""
    events: list[str] = []
    style, mode = SubtitleStyle(), "static"
    if _captions_on(tl):
        style, mode = tl.subtitles.style, tl.subtitles.mode
        for seg in tl.subtitles.segments:
            events += _segment(seg, style, mode)
    for s, start, length in zip(tl.scenes, tl.scene_starts(), tl.scene_durations()):
        for c in s.callouts:
            events += _callout(c, start, length)
    if not events:
        return None
    return "\n".join([
        "[Script Info]", "ScriptType: v4.00+",
        f"PlayResX: {tl.canvas.width}", f"PlayResY: {tl.canvas.height}",
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "YCbCr Matrix: TV.709", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding",
        _style("Caption", style, tl, karaoke=mode.startswith("karaoke")),
        _style("Callout", _callout_style(tl), tl), "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *events, "",
    ])
