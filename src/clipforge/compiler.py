"""Timeline -> FFmpeg arguments (TIMELINE_SPEC.md section 5). Pure: reads no files and runs nothing.

No free text from the timeline reaches the filter graph. Captions go into an .ass file (captions.py), asset
paths are separate arguments, and stream labels are numbers. The graph holds only numbers, colours and names
from fixed lists, so there is nothing to escape.
"""
from __future__ import annotations

from bisect import bisect
from dataclasses import dataclass
from itertools import accumulate, pairwise
from math import ceil
from pathlib import Path

from clipforge.timeline.models import AudioTrack, ImageScene, KenBurns, Scene, SceneFx, Timeline, VideoScene

CAPTIONS_FILE = "subs.ass"  # relative: FFmpeg runs in the work directory, so no path needs quoting in the graph

# Only plain media containers. Playlists (HLS, concat) could make FFmpeg open other files or URLs.
MEDIA_FORMATS = "mov,matroska,avi,mpegts,gif,wav,mp3,flac,ogg,aac,aiff"


class RenderError(ValueError):
    """The timeline is valid but cannot be rendered. Trying again will not help."""


@dataclass(frozen=True)
class Media:
    path: Path
    duration: float | None = None  # seconds; None when the file does not say


def sound_of(src: str) -> tuple[str, str]:
    """The key of a file that is used as an audio track. A scene can use the same file, for its pictures."""
    return "sound", src


# src of a scene -> Media; sound_of(src) of an audio track -> Media, or None for a missing file of an optional track
MediaMap = dict[str | tuple[str, str], Media | None]


def num(x: float) -> str:
    text = f"{x:.6f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def check_supported(tl: Timeline) -> None:
    """Refuse what this renderer would otherwise ignore."""
    found = []
    if tl.export_preset.video_codec != "libx264":
        found.append(f"export_preset.video_codec '{tl.export_preset.video_codec}'")
    if tl.export_preset.container != "mp4":
        found.append(f"export_preset.container '{tl.export_preset.container}'")
    if tl.beat_grid and tl.beat_grid.offset:
        found.append("beat_grid.offset")
    if _has_alpha(tl.canvas.background_color):
        found.append("a transparent canvas.background_color")
    found += [f"a transparent color in scene '{s.id}'" for s in tl.scenes if s.type == "color" and _has_alpha(s.color)]
    if tl.subtitles:
        if tl.subtitles.source == "file":
            found.append("subtitles.source 'file'")
        if any(s and s.font_file for s in (tl.subtitles.style, tl.subtitles.callout_style)):
            found.append("font_file")
    if found:
        raise RenderError("not supported by this renderer yet: " + ", ".join(found))


def _has_alpha(color: str) -> bool:
    return len(color) == 9 and color[7:].upper() != "FF"


def _rgb(color: str) -> str:
    return "0x" + color[1:7]


# --------------------------------------------------------------------------- video


BT709 = "out_color_matrix=bt709:out_range=tv"  # the colours of the finished file


def _fit(k: int, mode: str, w: int, h: int, background: str) -> str:
    cover = f"scale={w}:{h}:force_original_aspect_ratio=increase:flags="
    inside = f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos"
    if mode == "cover":
        return f"{cover}lanczos,crop={w}:{h},setsar=1"
    if mode == "contain":
        return f"{inside},pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color={_rgb(background)},setsar=1"
    return (f"split=2[s{k}bg][s{k}fg];"
            f"[s{k}bg]{cover}bilinear,crop={w}:{h},gblur=sigma={num(max(10, w / 27))},eq=brightness=-0.08[s{k}blur];"
            f"[s{k}fg]{inside}[s{k}front];"
            f"[s{k}blur][s{k}front]overlay=(W-w)/2:(H-h)/2,setsar=1")


def _zoompan(m: KenBurns, length: int, first: int, frames: int, w: int, h: int, fps: int, add: str = "") -> str:
    """`frames` frames, from frame `first` on, of a move that takes `length` frames. `add` shifts the position."""
    p = f"({f'(on+{first})' if first else 'on'}/{max(1, length - 1)})"
    e = {"linear": p, "ease_in_out": f"((1-cos(PI*{p}))/2)", "ease_out": f"(1-pow(1-{p},2))"}[m.easing]

    def ease(a: float, b: float) -> str:
        return f"{num(a)}+({num(b - a)})*{e}"

    def corner(size: str, a: float, b: float) -> str:
        return f"max(0,min({size}-{size}/zoom,({ease(a, b)})*{size}-{size}/zoom/2))"

    # One frame more than needed: the fps filter that follows drops zoompan's last frame (section 5.2).
    return (f"zoompan=z='{ease(m.zoom_start, m.zoom_end)}'"
            f":x='{add}{corner('iw', m.focus_start.x, m.focus_end.x)}'"
            f":y='{add}{corner('ih', m.focus_start.y, m.focus_end.y)}'"
            f":d={frames + 1}:s={w}x{h}:fps={fps},setsar=1")


def _move(k: int, m: KenBurns, length: int, first: int, frames: int, w: int, h: int, fps: int) -> str:
    """Pan and zoom over a yuv420p picture, one plane at a time (section 5.2).

    zoompan rounds a position down to a whole pixel, and in yuv420p to every second one. That would double the steps of
    a slow move. A pixel of the colour planes is as wide as two of the picture, so they take the nearest one.
    """
    luma = _zoompan(m, length, first, frames, w, h, fps)
    colour = _zoompan(m, length, first, frames, w // 2, h // 2, fps, "0.5+")
    return (f"extractplanes=y+u+v[s{k}y][s{k}u][s{k}v];\n[s{k}y]{luma}[s{k}ym];\n[s{k}u]{colour}[s{k}um];\n"
            f"[s{k}v]{colour}[s{k}vm];\n[s{k}ym][s{k}um][s{k}vm]mergeplanes=format=yuv420p:map1s=1:map2s=2,"
            "setparams=range=tv:colorspace=bt709")


def _grade(fx: SceneFx | None) -> list[str]:
    if not fx or not fx.grade:
        return []
    g = fx.grade
    return [f"eq=brightness={num(g.brightness)}:contrast={num(g.contrast)}"
            f":saturation={num(g.saturation)}:gamma={num(g.gamma)}"]


def _lens(fx: SceneFx | None) -> list[str]:
    """Effects that stay in place while the picture moves."""
    if not fx:
        return []
    out = []
    if fx.vignette:
        out.append(f"vignette=angle={num(fx.vignette.angle)}")
    if fx.grain:
        out.append(f"noise=alls={fx.grain}:allf=t")
    return out


def _still(k: int, s: ImageScene, w: int, h: int, background: str) -> str:
    """Everything that can be done to the picture once, before frames are made from it: size, grade and final colours.

    FFmpeg would otherwise carry RGB or yuv444p through zoompan, which is slower, and convert every frame afterwards
    (section 5.2).
    """
    fit, grade = _fit(k, s.fit, w, h, background), _grade(s.fx)
    if s.fit == "cover":  # graded at its own size and converted while it is scaled: only one frame of 4320x7680 pixels
        return ",".join([*(["format=yuv444p", *grade] if grade else []),
                         fit.replace("flags=lanczos", f"flags=lanczos:{BT709}"), "format=yuv420p"])
    if grade:  # the bars are graded too; yuv420p already in front of them halves the size of the pictures in between
        fit = fit.replace("flags=lanczos", "flags=lanczos,format=yuv420p")
    return ",".join([fit, *grade, f"scale={BT709}", "format=yuv420p"])


def _scene(k: int, s: Scene, length: int, first: int, stop: int, tl: Timeline, media: MediaMap,
           n_inputs: int) -> tuple[list[str], str]:
    """Input arguments and the filter chain that ends in [s<k>] with exactly the frames first..stop-1 of the scene."""
    frames = stop - first
    w, h, fps = tl.canvas.width, tl.canvas.height, tl.canvas.fps
    inputs: list[str] = []
    spare = num((frames + 1) / fps)  # one frame more than the trim below keeps
    if isinstance(s, ImageScene):
        # pattern_type none: a '%' in the file name is not a sequence pattern
        inputs = ["-f", "image2", "-pattern_type", "none", "-framerate", str(fps), "-i", str(media[s.src].path)]
        n = s.motion.supersample if s.motion else 1
        head = [f"[{n_inputs}:v]{_still(k, s, w * n, h * n, tl.canvas.background_color)}",
                _move(k, s.motion, length, first, frames, w, h, fps) if s.motion else f"tpad=stop_mode=clone:stop={frames}"]
    elif isinstance(s, VideoScene):
        loop = s.loop_if_short and not s.trim_in
        if s.loop_if_short and s.trim_in:
            # -stream_loop would go back to the start of the file and show the part that trim_in skips.
            left = (media[s.src].duration or 0) - s.trim_in
            if left < (length - 2) / fps * s.speed:  # up to two missing frames are filled by tpad below
                raise RenderError(f"scene '{s.id}': only {num(max(0, left))} s of the clip are left after trim_in, and "
                                  "looping a trimmed clip is not supported yet. Make the scene shorter, set "
                                  "loop_if_short to false to freeze the last frame, or cut the file")
        inputs = ["-format_whitelist", MEDIA_FORMATS, "-ss", num(s.trim_in),
                  *(["-stream_loop", "-1"] if loop else []), "-i", str(media[s.src].path)]
        head = [f"[{n_inputs}:v]setpts=(PTS-STARTPTS)/{num(s.speed)}", f"fps={fps}"]
        if not loop:
            head.append(f"tpad=stop_mode=clone:stop_duration={num((length + 1) / fps)}")
        if first:
            head += [f"trim=start_frame={first}", "setpts=PTS-STARTPTS"]
        head.append(_fit(k, s.fit, w, h, tl.canvas.background_color))
    else:
        head = [f"color=c={_rgb(s.color)}:s={w}x{h}:r={fps}:d={spare}"]
    exact = [f"fps={fps}", f"trim=end_frame={frames}", f"settb=1/{fps}", "setpts=PTS-STARTPTS"]
    if isinstance(s, ImageScene):  # graded and converted already, see _still
        return inputs, ",".join([*head, *_lens(s.fx), *exact]) + f"[s{k}]"
    return inputs, ",".join([*head, *_grade(s.fx), *_lens(s.fx), *exact, f"scale={BT709}", "format=yuv420p"]) + f"[s{k}]"


def _frames(tl: Timeline) -> tuple[list[int], list[int]]:
    """Length of every scene and of every overlap. Whole frames, so rounding cannot build up over many scenes."""
    fps = tl.canvas.fps
    return [round(d * fps) for d in tl.scene_durations()], [round(t * fps) for t in tl.transition_durations()]


PART_FILES = 5  # FFmpeg opens every picture and clip of a run at its start and keeps their memory until its end


def split(tl: Timeline, seconds: float) -> list[tuple[int, int]]:
    """Cut the video into parts of about `seconds`, shorter when there are many pictures and clips.

    The parts are equally long, so many short pictures close together still share one part.

    Returns (first frame, frame after the last one) of every part. A cut never falls into a transition. It falls on the
    first frame that a scene has for itself. When none is near, a long picture or colour is cut in the middle, but not a
    clip: the next part would decode everything before the cut for nothing.
    """
    lengths, overlaps = _frames(tl)
    total = sum(lengths) - sum(overlaps)
    begins = [0, *accumulate(length - overlap for length, overlap in zip(lengths, overlaps))]
    alone = [begin + overlap for begin, overlap in zip(begins, [0, *overlaps])]
    files = sum(s.type != "color" for s in tl.scenes)
    n = max(1, round(total / (seconds * tl.canvas.fps)), ceil(files / PART_FILES))
    cuts = [0]
    for i in range(1, n):
        wanted = round(i * total / n)
        cut = min(alone, key=lambda frame: abs(frame - wanted))
        if abs(cut - wanted) > total / n / 4:
            k = bisect(begins, wanted) - 1
            cut = alone[k] if tl.scenes[k].type == "video" else max(alone[k], wanted)
        if cut > cuts[-1]:
            cuts.append(cut)
    return list(pairwise([*cuts, total]))


def _video(tl: Timeline, media: MediaMap, captions: bool, part: tuple[int, int] | None = None) -> tuple[list[str], list[str]]:
    fps = tl.canvas.fps
    lengths, overlaps = _frames(tl)
    start, end = part or (0, sum(lengths) - sum(overlaps))
    kinds = {(t.from_scene, t.to_scene): t.type for t in tl.transitions}
    inputs, chains, shown, begin = [], [], [], 0
    for k, s in enumerate(tl.scenes):
        first, stop = max(0, start - begin), min(lengths[k], end - begin)
        if first < stop:
            args, chain = _scene(k, s, lengths[k], first, stop, tl, media, inputs.count("-i"))
            inputs += args
            chains.append(chain)
            shown.append((k, stop - first))
        begin += lengths[k] - (overlaps[k] if k < len(overlaps) else 0)
    # Time is counted in frames (settb). In microseconds the rounding of one xfade adds to the next one: a later scene
    # runs a frame late, and a part can get a frame too many, which would delay everything after it.
    (k, length), *rest = shown
    last = f"s{k}"
    for k, frames in rest:
        if overlap := overlaps[k - 1]:
            kind = kinds[tl.scenes[k - 1].id, tl.scenes[k].id]
            join = f"xfade=transition={kind}:duration={num(overlap / fps)}:offset={num((length - overlap) / fps)}"
        else:
            join = f"concat=n=2:v=1:a=0,settb=1/{fps}"
        chains.append(f"[{last}][s{k}]{join}[x{k - 1}]")
        last, length = f"x{k - 1}", length + frames - overlap
    burn = f"ass=filename={CAPTIONS_FILE}," if captions else ""
    if burn and start:  # captions are timed from the start of the whole video
        burn = f"setpts=round((N+{start})/{fps}/TB),{burn}setpts=PTS-STARTPTS,"
    chains.append(f"[{last}]{burn}format=yuv420p[vout]")
    return inputs, chains


# --------------------------------------------------------------------------- audio


def _clip_length(a: AudioTrack, media: Media, total: float) -> float:
    room = total - a.start
    if room <= 0:
        raise RenderError(f"audio track '{a.id}' starts at {num(a.start)} s, after the video ends at {num(total)} s")
    length = room
    if a.duration is not None:
        length = min(length, a.duration)
    if media.duration is not None and not a.loop:
        if a.trim_in >= media.duration:
            raise RenderError(f"audio track '{a.id}': trim_in is past the end of the file ({num(media.duration)} s)")
        length = min(length, media.duration - a.trim_in)
    if a.fade_in + a.fade_out > length + 1e-6:
        raise RenderError(f"audio track '{a.id}': fades are longer than the {num(length)} s that are heard")
    return length


def _audio(tl: Timeline, media: MediaMap, n_inputs: int) -> tuple[list[str], list[str]]:
    """Input arguments and chains that end in [mix], `total` seconds of 48 kHz stereo."""
    total = tl.total_duration()
    T = num(total)
    index = {a.id: i for i, a in enumerate(tl.audio_tracks)}
    listeners: dict[int, list[int]] = {}  # track -> the tracks that duck under it
    for i, a in enumerate(tl.audio_tracks):
        for key in dict.fromkeys(a.ducking.under if a.ducking else []):
            listeners.setdefault(index[key], []).append(i)

    inputs, chains = [], []
    for i, a in enumerate(tl.audio_tracks):
        m = media[sound_of(a.src)]
        if m is None:
            chain = [f"anullsrc=r=48000:cl=stereo,atrim=end={T}"]
        else:
            length = _clip_length(a, m, total)
            head = [f"atrim=start={num(a.trim_in)}:duration={num(length)}", "asetpts=PTS-STARTPTS"]
            if a.loop and a.trim_in:
                # -stream_loop goes back to the start of the file, before trim_in. aloop repeats what is left.
                head = [f"atrim=start={num(a.trim_in)}", "asetpts=PTS-STARTPTS", "aloop=loop=-1:size=2147483647",
                        f"atrim=end={num(length)}"]
            chain = [f"[{n_inputs + inputs.count('-i')}:a]{head[0]}", *head[1:],
                     "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo",
                     f"volume={num(a.gain_db)}dB"]
            if a.fade_in:
                chain.append(f"afade=t=in:st=0:d={num(a.fade_in)}")
            if a.fade_out:
                chain.append(f"afade=t=out:st={num(length - a.fade_out)}:d={num(a.fade_out)}")
            if a.start:
                chain.append(f"adelay=delays={round(a.start * 1000)}:all=1")
            chain += [f"apad=whole_dur={T}", f"atrim=end={T}"]
            inputs += ["-format_whitelist", MEDIA_FORMATS, *(["-stream_loop", "-1"] if a.loop and not a.trim_in else []),
                       "-i", str(m.path)]
        out = f"a{i}"
        if users := listeners.get(i):
            chain.append(f"asplit={len(users) + 1}")
            out = f"a{i}][" + "][".join(f"a{i}key{u}" for u in users)
        chains.append(",".join(chain) + f"[{out}]")

    mix = []
    for i, a in enumerate(tl.audio_tracks):
        mix.append(f"[a{i}]")
        if not a.ducking:
            continue
        d = a.ducking
        keys = [f"[a{index[key]}key{i}]" for key in dict.fromkeys(d.under)]
        key = keys[0]
        if len(keys) > 1:
            key = f"[a{i}keys]"
            chains.append(f"{''.join(keys)}amix=inputs={len(keys)}:normalize=0{key}")
        chains.append(f"[a{i}]{key}sidechaincompress=threshold={num(10 ** (d.threshold_db / 20))}:ratio={num(d.ratio)}"
                      f":attack={num(d.attack_ms)}:release={num(d.release_ms)}:makeup={num(10 ** (d.makeup_db / 20))}"
                      f":knee={num(d.knee)}:detection=rms:link=average[a{i}duck]")
        mix[-1] = f"[a{i}duck]"
    chains.append(f"{''.join(mix)}amix=inputs={len(mix)}:duration=longest:normalize=0[mix]")
    return inputs, chains


def loudnorm(tl: Timeline, measured: dict[str, str] | None = None) -> str:
    """One constant gain when the first pass has measured the mix, otherwise a gain that follows the sound."""
    goal = tl.export_preset.loudness
    out = f"loudnorm=I={num(goal.integrated_lufs)}:TP={num(goal.true_peak_dbtp)}:LRA={num(goal.lra)}"
    if measured:
        m = {k: float(measured[k]) for k in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")}
        if (above := m["input_i"]) > 0:  # loudnorm takes no measured loudness above 0 LUFS, so lower the mix first
            out = f"volume=-{num(above)}dB,{out}"
            m |= {k: m[k] - above for k in ("input_i", "input_tp", "input_thresh")}
        m = {k: num(v) for k, v in m.items()}
        out += (f":measured_I={m['input_i']}:measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}"
                f":measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true")
    return out


# --------------------------------------------------------------------------- whole commands


def compile_measure(tl: Timeline, media: MediaMap) -> list[str]:
    """First pass: the sound only, printing loudness statistics as JSON to stderr."""
    inputs, chains = _audio(tl, media, 0)
    graph = ";\n".join([*chains, f"[mix]{loudnorm(tl)}:print_format=json[aout]"])
    return [*inputs, "-filter_complex", graph, "-map", "[aout]", "-f", "null", "-"]


# Without these FFmpeg copies tags of the first input, such as the GPS position of a phone clip.
NO_TAGS = ["-map_metadata", "-1", "-map_chapters", "-1"]


BUFFER_START = 0.9  # x264 assumes that a player has filled this much of its buffer before it starts


def buffer_after(tl: Timeline, frame_sizes: list[int], level: float = BUFFER_START) -> float:
    """How full a player's buffer is, from 0 to 1, after frames of these sizes in bytes.

    This is the model behind -maxrate and -bufsize: data arrives at the highest allowed bitrate, the buffer holds two
    seconds of it, and every frame takes its size out.
    """
    if not tl.export_preset.max_bitrate_kbps:
        return level
    rate = tl.export_preset.max_bitrate_kbps * 1000
    for size in frame_sizes:
        level = min(1.0, level + (rate / tl.canvas.fps - 8 * size) / (2 * rate))
    return max(0.0, level)


def _encode_video(tl: Timeline, buffer: float = BUFFER_START) -> list[str]:
    e, fps = tl.export_preset, tl.canvas.fps
    limit = []
    if e.max_bitrate_kbps:
        limit = ["-maxrate", f"{e.max_bitrate_kbps}k", "-bufsize", f"{2 * e.max_bitrate_kbps}k"]
        if buffer != BUFFER_START:  # 0 bits would mean "not set"
            limit += ["-rc_init_occupancy", str(max(1, round(buffer * 2000 * e.max_bitrate_kbps)))]
    return ["-c:v", "libx264", "-preset", e.preset, "-crf", str(e.crf), "-profile:v", e.profile, "-level:v", e.level,
            "-pix_fmt", tl.canvas.pixel_format, "-r", str(fps), "-g", str(max(1, round(e.gop_seconds * fps))),
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv", *limit]


def _encode_audio(tl: Timeline) -> list[str]:
    e = tl.export_preset
    return ["-c:a", "aac", "-b:a", f"{e.audio_bitrate_kbps}k", "-ar", str(e.sample_rate), "-ac", "2"]


def _finish(tl: Timeline, output: str) -> list[str]:
    return ["-t", num(tl.total_duration()), *(["-movflags", "+faststart"] if tl.export_preset.faststart else []),
            "-f", "mp4", output]


def _sound(tl: Timeline, media: MediaMap, loudness: str, n_inputs: int) -> tuple[list[str], list[str]]:
    """Input arguments and chains that end in [aout]. `loudness` is a loudnorm(...) filter, or empty to leave the mix."""
    finish = f"aresample={tl.export_preset.sample_rate},atrim=end={num(tl.total_duration())}[aout]"
    if not tl.audio_tracks:
        return [], [f"anullsrc=r=48000:cl=stereo,{finish}"]
    inputs, chains = _audio(tl, media, n_inputs)
    return inputs, [*chains, f"[mix]{loudness + ',' if loudness else ''}{finish}"]


def compile_render(tl: Timeline, media: MediaMap, output: str, *, loudness: str = "",
                   captions: bool = False) -> list[str]:
    """The whole video in one FFmpeg run."""
    inputs, chains = _video(tl, media, captions)
    audio_inputs, audio_chains = _sound(tl, media, loudness, inputs.count("-i"))
    return ["-y", *inputs, *audio_inputs, "-filter_complex", ";\n".join([*chains, *audio_chains]),
            "-map", "[vout]", "-map", "[aout]", *NO_TAGS, *_encode_video(tl), *_encode_audio(tl), *_finish(tl, output)]


def compile_part(tl: Timeline, media: MediaMap, part: tuple[int, int], output: str, *, captions: bool = False,
                 buffer: float = BUFFER_START) -> list[str]:
    """The pictures of one part from split(), encoded as in the finished file.

    `buffer` is what the parts before this one leave of the player's buffer. Without it every part would count on a
    nearly full one, and the joined file could break the bitrate limit.
    """
    inputs, chains = _video(tl, media, captions, part)
    return ["-y", *inputs, "-filter_complex", ";\n".join(chains), "-map", "[vout]", *NO_TAGS,
            *_encode_video(tl, buffer), "-f", "mp4", output]


def compile_join(tl: Timeline, media: MediaMap, parts_list: str, output: str, *, loudness: str = "") -> list[str]:
    """The whole sound, and the parts named in the file `parts_list`, which are not encoded again."""
    inputs, chains = _sound(tl, media, loudness, 1)
    return ["-y", "-f", "concat", "-i", parts_list, *inputs, "-filter_complex", ";\n".join(chains),
            "-map", "0:v", "-map", "[aout]", *NO_TAGS, "-c:v", "copy", *_encode_audio(tl), *_finish(tl, output)]
