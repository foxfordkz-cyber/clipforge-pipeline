"""Timeline -> FFmpeg arguments (TIMELINE_SPEC.md section 5). Pure: reads no files and runs nothing.

No free text from the timeline reaches the filter graph. Captions go into an .ass file (captions.py), asset
paths are separate arguments, and stream labels are numbers. The graph holds only numbers, colours and names
from fixed lists, so there is nothing to escape.
"""
from __future__ import annotations

from dataclasses import dataclass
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


# src -> Media, or None for a missing file of an optional audio track
MediaMap = dict[str, Media | None]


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


def _zoompan(m: KenBurns, frames: int, w: int, h: int, fps: int) -> str:
    p = f"(on/{max(1, frames - 1)})"
    e = {"linear": p, "ease_in_out": f"((1-cos(PI*{p}))/2)", "ease_out": f"(1-pow(1-{p},2))"}[m.easing]

    def ease(a: float, b: float) -> str:
        return f"{num(a)}+({num(b - a)})*{e}"

    def corner(size: str, a: float, b: float) -> str:
        return f"max(0,min({size}-{size}/zoom,({ease(a, b)})*{size}-{size}/zoom/2))"

    # One frame more than needed: the fps filter that follows drops zoompan's last frame (section 5.2).
    return (f"zoompan=z='{ease(m.zoom_start, m.zoom_end)}'"
            f":x='{corner('iw', m.focus_start.x, m.focus_end.x)}'"
            f":y='{corner('ih', m.focus_start.y, m.focus_end.y)}'"
            f":d={frames + 1}:s={w}x{h}:fps={fps},setsar=1")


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
    """Everything that can be done to the picture once, before it becomes a frame for every 1/fps seconds.

    The frames are then made from yuv420p in the final colours. FFmpeg would otherwise carry RGB or yuv444p through
    zoompan, which is two to four times slower, and convert every frame afterwards (section 5.2).
    """
    fit, grade = _fit(k, s.fit, w, h, background), _grade(s.fx)
    if s.fit == "cover" and not grade:  # one step instead of two saves a second frame of up to 4320x7680 pixels
        return fit.replace("flags=lanczos", f"flags=lanczos:{BT709}") + ",format=yuv420p"
    return ",".join([fit, *grade, f"scale={BT709}", "format=yuv420p"])


def _scene(k: int, s: Scene, frames: int, tl: Timeline, media: MediaMap, n_inputs: int) -> tuple[list[str], str]:
    """Input arguments and the filter chain that ends in [s<k>] with exactly `frames` frames."""
    w, h, fps = tl.canvas.width, tl.canvas.height, tl.canvas.fps
    inputs: list[str] = []
    spare = num((frames + 1) / fps)  # one frame more than the trim below keeps
    if isinstance(s, ImageScene):
        # pattern_type none: a '%' in the file name is not a sequence pattern
        inputs = ["-f", "image2", "-pattern_type", "none", "-framerate", str(fps), "-i", str(media[s.src].path)]
        n = s.motion.supersample if s.motion else 1
        head = [f"[{n_inputs}:v]{_still(k, s, w * n, h * n, tl.canvas.background_color)}",
                _zoompan(s.motion, frames, w, h, fps) if s.motion else f"tpad=stop_mode=clone:stop={frames}"]
    elif isinstance(s, VideoScene):
        loop = s.loop_if_short and not s.trim_in
        if s.loop_if_short and s.trim_in:
            # -stream_loop would go back to the start of the file and show the part that trim_in skips.
            left = (media[s.src].duration or 0) - s.trim_in
            if left < (frames - 2) / fps * s.speed:  # up to two missing frames are filled by tpad below
                raise RenderError(f"scene '{s.id}': only {num(max(0, left))} s of the clip are left after trim_in, and "
                                  "looping a trimmed clip is not supported yet. Make the scene shorter, set "
                                  "loop_if_short to false to freeze the last frame, or cut the file")
        inputs = ["-format_whitelist", MEDIA_FORMATS, "-ss", num(s.trim_in),
                  *(["-stream_loop", "-1"] if loop else []), "-i", str(media[s.src].path)]
        head = [f"[{n_inputs}:v]setpts=(PTS-STARTPTS)/{num(s.speed)}", f"fps={fps}"]
        if not loop:
            head.append(f"tpad=stop_mode=clone:stop_duration={spare}")
        head.append(_fit(k, s.fit, w, h, tl.canvas.background_color))
    else:
        head = [f"color=c={_rgb(s.color)}:s={w}x{h}:r={fps}:d={spare}"]
    exact = [f"fps={fps}", f"trim=end_frame={frames}", "settb=AVTB", "setpts=PTS-STARTPTS"]
    if isinstance(s, ImageScene):  # graded and converted already, see _still
        return inputs, ",".join([*head, *_lens(s.fx), *exact]) + f"[s{k}]"
    return inputs, ",".join([*head, *_grade(s.fx), *_lens(s.fx), *exact, f"scale={BT709}", "format=yuv420p"]) + f"[s{k}]"


def _video(tl: Timeline, media: MediaMap, captions: bool) -> tuple[list[str], list[str]]:
    fps = tl.canvas.fps
    # Whole frames from here on, so rounding cannot build up over many scenes.
    lengths = [round(d * fps) for d in tl.scene_durations()]
    overlaps = [round(t * fps) for t in tl.transition_durations()]
    kinds = {(t.from_scene, t.to_scene): t.type for t in tl.transitions}
    inputs, chains = [], []
    for k, s in enumerate(tl.scenes):
        args, chain = _scene(k, s, lengths[k], tl, media, inputs.count("-i"))
        inputs += args
        chains.append(chain)
    last, length = "s0", lengths[0]
    for k, overlap in enumerate(overlaps):
        if overlap:
            kind = kinds[tl.scenes[k].id, tl.scenes[k + 1].id]
            join = f"xfade=transition={kind}:duration={num(overlap / fps)}:offset={num((length - overlap) / fps)}"
        else:
            join = "concat=n=2:v=1:a=0"
        chains.append(f"[{last}][s{k + 1}]{join}[x{k}]")
        last, length = f"x{k}", length + lengths[k + 1] - overlap
    chains.append(f"[{last}]" + (f"ass=filename={CAPTIONS_FILE}," if captions else "") + "format=yuv420p[vout]")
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
        m = media[a.src]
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
        m = {k: num(float(measured[k])) for k in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")}
        out += (f":measured_I={m['input_i']}:measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}"
                f":measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true")
    return out


# --------------------------------------------------------------------------- whole commands


def compile_measure(tl: Timeline, media: MediaMap) -> list[str]:
    """First pass: the sound only, printing loudness statistics as JSON to stderr."""
    inputs, chains = _audio(tl, media, 0)
    graph = ";\n".join([*chains, f"[mix]{loudnorm(tl)}:print_format=json[aout]"])
    return [*inputs, "-filter_complex", graph, "-map", "[aout]", "-f", "null", "-"]


def compile_render(tl: Timeline, media: MediaMap, output: str, *, loudness: str = "",
                   captions: bool = False) -> list[str]:
    """Second pass: the video file. `loudness` is a loudnorm(...) filter, or empty to leave the mix as it is."""
    inputs, chains = _video(tl, media, captions)
    T, e, fps = num(tl.total_duration()), tl.export_preset, tl.canvas.fps
    finish = f"aresample={e.sample_rate},atrim=end={T}[aout]"
    if tl.audio_tracks:
        audio_inputs, audio_chains = _audio(tl, media, inputs.count("-i"))
        inputs += audio_inputs
        chains += [*audio_chains, f"[mix]{loudness + ',' if loudness else ''}{finish}"]
    else:
        chains.append(f"anullsrc=r=48000:cl=stereo,{finish}")
    limit = ["-maxrate", f"{e.max_bitrate_kbps}k", "-bufsize", f"{2 * e.max_bitrate_kbps}k"] if e.max_bitrate_kbps else []
    return [
        "-y", *inputs, "-filter_complex", ";\n".join(chains), "-map", "[vout]", "-map", "[aout]",
        # Without these FFmpeg copies tags of the first input, such as the GPS position of a phone clip.
        "-map_metadata", "-1", "-map_chapters", "-1",
        "-c:v", "libx264", "-preset", e.preset, "-crf", str(e.crf), "-profile:v", e.profile, "-level:v", e.level,
        "-pix_fmt", tl.canvas.pixel_format, "-r", str(fps), "-g", str(max(1, round(e.gop_seconds * fps))),
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv", *limit,
        "-c:a", "aac", "-b:a", f"{e.audio_bitrate_kbps}k", "-ar", str(e.sample_rate), "-ac", "2",
        "-t", T, *(["-movflags", "+faststart"] if e.faststart else []), "-f", "mp4", output,
    ]
