# clipforge-pipeline: Timeline Specification v1.0

Status: draft for implementation · Target: FFmpeg 6.1 / 7.x with `--enable-libass` · Output: vertical 9:16, 1080x1920 (720x1280 preview), 30 or 60 fps, H.264/AAC MP4

A timeline is one JSON document that fully describes a render. The renderer is a pure function
`render(timeline, asset_root) -> video.mp4`: the same timeline plus the same asset bytes plus the same renderer version produce the same output, and that triple is the job's idempotency key (see `WORKER_ARCHITECTURE.md`).

Contents

1. Conventions
2. Object model (field reference)
3. Validation rules that JSON Schema cannot express
4. UI safe zones for 1080x1920
5. FFmpeg compilation: exact filtergraph formulas
   5.1 Scene normalisation · 5.2 Ken Burns (`zoompan`) without jitter · 5.3 `xfade` offsets across N scenes · 5.4 Audio: ducking and `loudnorm` · 5.5 Subtitles: ASS karaoke and `ass=` in Docker · 5.6 Encoder settings
6. A complete compiled example
7. What was verified, and how
8. Appendix A: Pydantic v2 models (normative)
9. Appendix B: JSON Schema (generated from Appendix A)

---

## 1. Conventions

| Topic | Rule |
|---|---|
| Time | Seconds as JSON numbers. Every duration and offset is **quantised to the frame grid**: `q(t) = round(t * fps) / fps`. The compiler works in frames internally (`D = round(d * fps)`) and only formats seconds when writing filter arguments. |
| Timeline clock | "Output time" is the time in the finished video. Scene starts, subtitle times, callout times (relative to their scene) and audio `start` are all output time. |
| Coordinates | Pixels on the canvas, origin top-left, `x` right, `y` down. ASS uses the same space because `PlayResX/PlayResY` = canvas size. |
| Normalised points | `focus.x`, `focus.y` in `[0,1]` of the (fitted) source frame. |
| Colour | `#RRGGBB` or `#RRGGBBAA`, where `AA` is **opacity** (`FF` = opaque). The ASS writer converts to `&HAABBGGRR` with **inverted** alpha (ASS `00` = opaque). |
| Paths | Relative to the job's asset root; absolute paths and `..` are rejected, so a timeline can never read outside its sandbox. |
| Loudness | LUFS / dBTP / LU as in EBU R128 and ITU-R BS.1770. |
| Versioning | `schema_version` is a string literal. Additive, optional fields bump the minor version; anything else bumps the major. |

## 2. Object model (field reference)

The normative definition is the Pydantic module in Appendix A; the JSON Schema in Appendix B is generated from it with `Timeline.model_json_schema()`. This table is the readable summary.

### 2.1 Root `Timeline`

| Field | Type | Default | Notes |
|---|---|---|---|
| `schema_version` | `"1.0"` | `"1.0"` | |
| `project` | `Project` | required | metadata only, never affects pixels |
| `canvas` | `Canvas` | 1080x1920@30 | |
| `beat_grid` | `BeatGrid \| null` | `null` | required if any scene uses `duration_beats` |
| `audio_tracks` | `AudioTrack[]` (≤16) | `[]` | empty = silent output |
| `scenes` | `Scene[]` (1..500) | required | discriminated by `type` |
| `transitions` | `Transition[]` | `[]` | a missing pair means a hard cut |
| `subtitles` | `Subtitles \| null` | `null` | |
| `export_preset` | `ExportPreset` | H.264 CRF 18, AAC 192k, -14 LUFS | |

### 2.2 `project`

`id` (slug, `^[a-z0-9][a-z0-9_-]{0,63}$`), `title` (1..200), `description`, `author`, `language` (BCP-47-like, e.g. `en`, `ru`, `kk-KZ`), `tags` (≤20).

### 2.3 `canvas`

| Field | Values | Notes |
|---|---|---|
| `width`, `height` | 1080x1920 or 720x1280 | validator enforces 9:16 |
| `fps` | `30`, `60` | constant frame rate; every source is resampled to it |
| `background_color` | colour | used by `fit: contain` padding |
| `safe_zone` | `composite` \| `tiktok` \| `reels` \| `shorts` \| `none` | picks the margin table in section 4 |
| `pixel_format` | `yuv420p` | the only format every platform accepts |

### 2.4 `audio_tracks[]`

| Field | Type / range | Default | Notes |
|---|---|---|---|
| `id` | slug | | unique |
| `role` | `voiceover` \| `music` \| `ambient` \| `sfx` | | only `music`/`ambient` may be ducked |
| `src` | asset path | | |
| `start` | s ≥ 0 | 0 | output time where the clip begins (`adelay`) |
| `trim_in` | s ≥ 0 | 0 | skipped from the source head (`atrim=start=`) |
| `duration` | s > 0 \| null | null | null = to end of source, or to timeline end if `loop` |
| `gain_db` | -60..20 | 0 | `volume=XdB` |
| `fade_in`, `fade_out` | s ≥ 0 | 0 | `afade`; fade-out starts at `clip_dur - fade_out` |
| `loop` | bool | false | `-stream_loop -1` on the input |
| `required` | bool | true | false: a missing file becomes `anullsrc` and a job warning (section 5.4.5) |
| `ducking` | `Ducking \| null` | null | see 5.4.2 |

`Ducking`: `under` (track ids, 1..8), `threshold_db` (-60..0, default -30), `ratio` (1..20, default 8), `attack_ms` (0.01..2000, default 20), `release_ms` (0.01..9000, default 400), `makeup_db` (0..36, default 0), `knee` (1..8, default 2.82843). The ranges are FFmpeg's own `sidechaincompress` ranges converted to dB.

### 2.5 `scenes[]` (discriminator `type`)

Common fields: `id`, exactly one of `duration` (s) or `duration_beats`, `fit` (`cover` \| `contain` \| `blur_pad`, default `cover`), `fx` (`grade` {brightness, contrast, saturation, gamma}, `vignette` {angle rad}, `grain` 1..60), `callouts[]`.

| `type` | Extra fields | Compiles to |
|---|---|---|
| `image` | `src`, `motion: KenBurns \| null` (default: gentle 1.00→1.12 zoom) | `motion` set: single-frame input → fit at N× → `zoompan`. `motion: null`: `-loop 1 -framerate fps -t d` |
| `video` | `src`, `trim_in`, `speed` (0.25..4), `loop_if_short` (default true) | `-ss trim_in [-stream_loop -1] -i` → `setpts=(PTS-STARTPTS)/speed,fps` → fit. `loop_if_short:false` freezes the last frame with `tpad=stop_mode=clone` |
| `color` | `color` | `color=` source |

`KenBurns`: `zoom_start`, `zoom_end` (1..4), `focus_start`, `focus_end` (points), `easing` (`linear` \| `ease_in_out` \| `ease_out`), `supersample` (1, 2, 4, 6, 8; default 4).

`Callout` (on-screen text such as code snippets): `text` (≤120), `start`, `end` (relative to the scene; null = scene end), `anchor` (ASS numpad 1..9), `x`, `y` (px; both or neither), `monospace`, `font_size` (px; null = the callout style's size, so one timeline can mix a large title with small code labels). Callouts are written into the same `.ass` file as captions, so one `ass` pass draws everything.

### 2.6 `transitions[]`

`from_scene`, `to_scene` (must be consecutive), `type` (`cut` or one of 31 `xfade` names: `fade, fadeblack, fadewhite, fadegrays, fadefast, fadeslow, dissolve, wipeleft/right/up/down, slideleft/right/up/down, smoothleft/right/up/down, circleopen, circleclose, radial, pixelize, hblur, zoomin, squeezeh, squeezev, coverup, coverdown, revealup, revealdown`), `duration` (0 for `cut`, otherwise ≥ 1 frame, ≤ 5 s). FFmpeg 6.1 and 7.1 accept 58 transition names; the schema exposes the 31 that read well in vertical video. Adding more is a non-breaking minor version.

### 2.7 `subtitles`

| Field | Values | Notes |
|---|---|---|
| `mode` | `karaoke_fill` (`\k`), `karaoke_sweep` (`\kf`), `active_word`, `word_pop`, `static` | see 5.5.3 |
| `source` | `inline` \| `file` | `file`: an `.ass` is burned as-is; a `.words.json` holds a `segments` array |
| `style` | `SubtitleStyle` | captions |
| `callout_style` | `SubtitleStyle \| null` | defaults to a boxed monospace style |
| `segments[]` | `{start, end, words[{text,start,end}]}` | word timings normally come from forced alignment (WhisperX, aeneas, Gentle) |

`SubtitleStyle`: `font_family`, `font_file`, `font_size` (px at PlayRes), `bold`, `italic`, `uppercase`, `letter_spacing`, `primary_color` (base / unsung), `highlight_color` (active / sung), `outline_color`, `shadow_color`, `outline`, `shadow`, `box` (ASS `BorderStyle=3`), `alignment` (numpad), `margin_l/r/v` (null = from safe zone), `max_chars_per_line` (6..60), `max_lines` (1..3), `pop_scale` (100..160 %).

### 2.8 `export_preset`

`container` (mp4, mov), `video_codec` (libx264, libx265), `crf`, `preset`, `profile`, `level`, `max_bitrate_kbps` (adds `-maxrate`/`-bufsize`), `gop_seconds`, `audio_codec` (aac), `audio_bitrate_kbps`, `sample_rate` (48000 default), `loudness` {`integrated_lufs` -14, `true_peak_dbtp` -1.5, `lra` 11, `two_pass` true}, `faststart`.

## 3. Validation rules that JSON Schema cannot express

These live in `@model_validator`s (Appendix A). A JSON-Schema-only client (an editor, a web form) must call the Pydantic validator, or a `/validate` endpoint backed by it, before submitting a job.

1. Canvas is exactly 9:16.
2. Scene ids and audio-track ids are unique.
3. Each scene has exactly one of `duration` / `duration_beats`; `duration_beats` requires `beat_grid`. `d = beats * 60 / bpm`, then frame-quantised.
4. A transition joins **consecutive** scenes, at most once per pair. `cut` ⇒ `duration == 0`; any other type ⇒ `duration ≥ 1/fps`.
5. **Overlap rule:** for every scene *k*, `t_in(k) + t_out(k) ≤ d_k − 1/fps`. Each scene keeps at least one frame that belongs to no transition, so two `xfade`s never compete for the same frames.
6. `ducking.under` refers to existing tracks; a track cannot duck under itself; ducking is only allowed on `music`/`ambient`.
7. Audio fades fit inside the clip.
8. Subtitle segments are sorted and non-overlapping; words are sorted, non-overlapping and inside their segment; no segment ends after the timeline.
9. Callouts end after they start and inside their scene.
10. 1080x1920 at 60 fps with libx264 needs level ≥ 4.2. 1080x1920 is 8160 macroblocks; levels 4.0/4.1 allow 245,760 MB/s, which is 30.1 fps at that size, while 4.2 allows 522,240 MB/s.

Asset checks (file exists, decodable, has the stream the scene needs) run in the worker after download, not in the model, because they need I/O.

## 4. UI safe zones for 1080x1920

None of the three platforms publishes a single pixel table in text. Meta publishes percentages; TikTok and YouTube publish template images. This is the sourcing behind each number:

| Profile | Top | Bottom | Left | Right | Source and status |
|---|---|---|---|---|---|
| `reels` (Instagram + Facebook Reels) | 269 | 672 | 65 | 65 | **Official.** Meta's ads guide (Facebook Reels video spec) says: "Consider leaving roughly 14% of the top, 35% of the bottom, and 6% on each side of your asset free". Pixels are those percentages of 1920 / 1080, rounded. |
| `tiktok` (In-Feed) | 240 | 660 | 120 | 120 | **Measured, not published.** TikTok's In-Feed spec says the safe zone depends on dimensions, caption length and add-ons, and ships downloadable templates without numbers. These values are ManyPixels' measurement of TikTok's "In-Feed Standard" template (720x1280, scaled ×1.5). The same source measured the right button column as 180 px wide, from y = 840 to the bottom; with an anchor link and a 4-line caption the bottom grows to **1014 px**. |
| `shorts` (YouTube Shorts) | 288 | 672 | 48 | 192 | **Third-party reading of Google's template.** AdKit reports that Google's transparent vertical template leaves the rectangle x 48..888, y 288..1248. Google's own pages give the overlay only as images, which could not be measured for this spec. |
| **`composite`** (default) | **288** | **672** | **120** | **192** | **Conservative composite** = the maximum of the three rows per edge. Safe rectangle: **x 120..888, y 288..1248 (768 x 960 px)**. It also clears TikTok's right button column (x ≥ 900). |
| `none` | 96 | 96 | 64 | 64 | broadcast-style title-safe margins for content that will not be posted to these apps |

For 720x1280 every value scales by 2/3.

**Caption placement.** For bottom-anchored captions (`alignment` 1-3) the compiler sets `MarginV = bottom` and `MarginL/R = left/right`, so the lowest text pixel sits at `y = 1920 − bottom` (1248 for `composite`). Two lines at `font_size` 76 with outline 6 occupy about y 1068..1248. Top-anchored text (7-9) uses `MarginV = top`; middle (4-6) uses 0.

**Long-description risk.** If the post will carry a long TikTok description, the bottom UI can grow to about 1014 px (safe bottom y ≈ 906). For that case set `alignment: 5` (middle) or `margin_v: 1020`.

**Re-checking.** Platform UIs change several times a year. Re-measure against the official templates (TikTok Ads Manager "safe zone" download; Google's universal safe-zone overlays; Meta's ads guide) when a platform redesigns, and update the `SAFE_ZONES_1080` table. The rest of the pipeline reads it from that one place.

## 5. FFmpeg compilation: exact filtergraph formulas

Notation: `W x H` canvas, `F` fps, `d_k` duration of scene *k* in seconds, `D_k = round(d_k · F)` frames, `t_k` overlap between scene *k* and *k+1* (0 for a cut), `N` scenes, `T` total output length.

### 5.1 Scene normalisation (every scene ends identically)

Every scene stream is forced into one canonical form, because `xfade` requires (FFmpeg docs) that "both inputs must be constant frame-rate and have the same resolution, pixel format, frame rate and timebase":

```
<scene chain>,fps=F,trim=end_frame=D_k,settb=AVTB,setpts=PTS-STARTPTS,
scale=out_color_matrix=bt709:out_range=tv,format=yuv420p[s_k]
```

* `trim=end_frame=D_k` makes the frame count exact, so offsets computed in 5.3 are exact.
* `settb=AVTB` gives every scene the same timebase. Without it, `xfade` fails with a timebase mismatch when a PNG scene meets an MP4 scene.
* `scale=out_color_matrix=bt709` matters: converting RGB images to YUV uses the BT.601 matrix by default, while the file is tagged BT.709, which shifts colours (reds go orange). Video sources keep their own matrix because `in_color_matrix` defaults to `auto`.

Fit modes (`S` = supersample factor for Ken Burns scenes, else 1):

```
cover    : scale=W*S:H*S:force_original_aspect_ratio=increase:flags=lanczos,crop=W*S:H*S,setsar=1
contain  : scale=W*S:H*S:force_original_aspect_ratio=decrease:flags=lanczos,
           pad=W*S:H*S:(ow-iw)/2:(oh-ih)/2:color=<background>,setsar=1
blur_pad : split=2[bg][fg];
           [bg]scale=W*S:H*S:force_original_aspect_ratio=increase:flags=bilinear,crop=W*S:H*S,
               gblur=sigma=max(10,W*S/27),eq=brightness=-0.08[bgb];
           [fg]scale=W*S:H*S:force_original_aspect_ratio=decrease:flags=lanczos[fgs];
           [bgb][fgs]overlay=(W-w)/2:(H-h)/2,setsar=1
```

Then `fx`, in this order: `eq=brightness=B:contrast=C:saturation=S:gamma=G` → `vignette=angle=A` → `noise=alls=N:allf=t`. Grain comes last so it is not blurred or graded.

Video scenes: `-ss <trim_in>` before `-i` (fast and, because the output is re-encoded, frame-accurate), `setpts=(PTS-STARTPTS)/speed`, then `fps=F` (drops or duplicates frames to reach the constant rate), then fit. `loop_if_short: true` adds `-stream_loop -1` to the input; `false` adds `tpad=stop_mode=clone:stop_duration=d_k`.

### 5.2 Ken Burns with `zoompan`, without jitter

**Why it shakes.** `zoompan` crops a window of `iw/zoom × ih/zoom` input pixels at `(x, y)` and scales it to `s`. The crop position is snapped to whole **input** pixels each frame. When the input is about the size of the output, one input pixel is about one output pixel. A slow zoom therefore moves in irregular 0-or-1-pixel steps, and the eye reads that as shaking.

**The fix: upscale first.** Fit the image to `S·W × S·H` (S = 4 by default), then `zoompan` down to `W×H`. The rounding step becomes `1/S` of an output pixel. Measured on a 5-second 1.0→1.1 zoom (section 7):

| `supersample` S | RMS deviation from ideal path | max deviation | frame-to-frame irregularity (std of 2nd difference) |
|---|---|---|---|
| 1 | 0.275 px | 0.686 px | 0.755 px |
| 2 | 0.143 px | 0.349 px | 0.399 px |
| **4 (default)** | **0.074 px** | **0.191 px** | **0.187 px** |
| 8 | 0.043 px | 0.107 px | 0.107 px |

Each doubling halves the error. S = 4 costs one 4320x7680 frame (≈ 50 MB in yuv420p, ≈ 100 MB in RGB) per scene, and it is computed once: an image input is a single frame, so the upscale runs once and `zoompan` emits `D + 1` frames from it (one is trimmed; see the notes below). Use S = 8 only for tiny sources or very slow pushes. Memory grows with S².

**Image input must be a single frame.** Do **not** use `-loop 1` with `zoompan`: `d` is "for how many frames the effect will last for single input image" (FFmpeg docs), so a looped input produces `D` frames per input frame.

**Formulas.** Progress `p = on / (D − 1)` (`on` = output frame number, 0..D−1), eased:

| easing | `e(p)` |
|---|---|
| linear | `p` |
| ease_in_out (cosine) | `(1 − cos(π·p)) / 2` |
| ease_out (quadratic) | `1 − (1 − p)²` |

```
z  = z0 + (z1 − z0) · e
cx = fx0 + (fx1 − fx0) · e          (focus, normalised)
cy = fy0 + (fy1 − fy0) · e
x  = clamp(cx·iw − (iw/zoom)/2, 0, iw − iw/zoom)
y  = clamp(cy·ih − (ih/zoom)/2, 0, ih − ih/zoom)
```

The filter as the compiler emits it (scene of 8 s at 30 fps, `D = 240`, zoom 1.00→1.12, focus drifting up, ease_in_out, S = 4):

```
[2:v]scale=4320:7680:force_original_aspect_ratio=increase:flags=lanczos,crop=4320:7680,setsar=1[s2f];
[s2f]zoompan=z='1+(0.12)*((1-cos(PI*(on/239)))/2)'
            :x='max(0,min(iw-iw/zoom,(0.5+(0)*((1-cos(PI*(on/239)))/2))*iw-iw/zoom/2))'
            :y='max(0,min(ih-ih/zoom,(0.5+(-0.1)*((1-cos(PI*(on/239)))/2))*ih-ih/zoom/2))'
            :d=241:s=1080x1920:fps=30,setsar=1,...
```

Notes:
* The zoom is written as a closed function of `on`, never as the common `z='zoom+0.0015'`. The incremental form drifts, depends on the frame count, and cannot ease.
* `iw/ih` inside `zoompan` are the *upscaled* sizes; the clamp keeps the window inside the image, so a focus near an edge never shows a black border.
* A pure pan uses `zoom_start = zoom_end > 1` (for example 1.08) and moves the focus. At zoom 1 there is nothing to pan across.
* An ultra-tall image (for example 1:3) with `cover` and a focus moving from `y=0` to `y=1` gives a vertical scroll. See `stress_test_edge_cases.json`.
* **`d = D + 1`, then `trim=end_frame=D`.** `zoompan` signals end of stream at the timestamp of its last frame, so the `fps` filter in the normalisation tail (5.1) treats that frame as having zero duration and drops it: `d=165` followed by `fps=30` yields 164 frames on FFmpeg 6.1. Asking for one extra frame and trimming to `D` gives exactly `D` frames whether or not a future FFmpeg changes this. The easing still divides by `D − 1`, so frame `D − 1` lands exactly on the end values. This was found by the benchmark's frame-count check (BENCHMARK_PLAN §8): without the extra frame, timelines that end on an image scene came out one frame short.
* `zoompan` also exposes `in`, `it`, `ot`, `px`, `py`, `pzoom`, `duration`; the option set `zoom|z, x, y, d, s, fps` is identical in 6.1, 7.1 and current master.

### 5.3 `xfade` offsets across N variable-length scenes

`xfade`'s `offset` is the "cross fade start relative to first input stream" (FFmpeg docs). The first input of transition *k* is the **accumulated** output of all previous transitions, so offsets accumulate.

**Closed form** (scenes `0..N−1`, transition *k* joins scene *k* and *k+1*):

```
offset_k = Σ_{i=0..k} d_i − Σ_{i=0..k} t_i
S_k      = Σ_{i<k} (d_i − t_i)                 (output start of scene k; S_0 = 0)
T        = Σ_{i=0..N−1} d_i − Σ_{k=0..N−2} t_k
```

Equivalently, as the compiler builds it: keep a running length `L` (starting at `L = d_0`). For each *k*: if `t_k = 0`, emit `concat=n=2:v=1:a=0` and `L += d_{k+1}`; else emit `xfade=transition=…:duration=t_k:offset=L−t_k` and `L += d_{k+1} − t_k`. Cuts use `concat` because `xfade` with a 0-length duration is not a cut. The final `L` must equal `T`; the compiler asserts it.

**Worked example** (`educational_explainer.json`): `d = [3.2, 8, 8, 8, 4]`, `t = [0.4, 0.4, 0.4, 0.4]`.

| k | offset_k | check |
|---|---|---|
| 0 | 3.2 − 0.4 = **2.8** | |
| 1 | 11.2 − 0.8 = **10.4** | |
| 2 | 19.2 − 1.2 = **18.0** | |
| 3 | 27.2 − 1.6 = **25.6** | T = 31.2 − 1.6 = **29.6 s** (ffprobe on the render: 29.600000) |

```
[s0][s1]xfade=transition=slideleft:duration=0.4:offset=2.8[x0];
[x0][s2]xfade=transition=slideleft:duration=0.4:offset=10.4[x1];
[x1][s3]xfade=transition=slideleft:duration=0.4:offset=18[x2];
[x2][s4]xfade=transition=fade:duration=0.4:offset=25.6[x3]
```

**Constraints** (rule 5 in section 3): `t_{k−1} + t_k ≤ d_k − 1/F`. All values are frame-quantised before summing; otherwise rounding accumulates and late offsets land between frames.

**Beat sync.** With a beat grid (`bpm`, `offset`), a scene of `b` beats lasts `b·60/bpm`. With only cuts, scene boundaries fall exactly on beats. A transition of length `t` pulls every later boundary earlier by `t`. To keep the grid, lengthen the outgoing scene by `t`. In `travel_cinematic_broll.json` (100 BPM, 0.6 s per beat) the rooftop scene is 9 beats instead of 8 because its dissolve into the sunset is 1 beat (0.6 s). The dissolve then runs exactly from beat 24 to beat 25, and every later cut stays on the grid.

**Cost note.** A chain of N−1 `xfade`s decodes every scene once; memory stays flat in N because each `xfade` only buffers its own overlap. For N > ~60 scenes, render in chunks of ~20 scenes to intermediate files and join them with the concat demuxer, so a crash does not lose the whole render.

### 5.4 Audio: per-track chain, ducking, mix, `loudnorm`

#### 5.4.1 Per-track chain

Every track becomes exactly `T` seconds of 48 kHz stereo float, so the mix needs no further alignment:

```
[i:a]atrim=start=<trim_in>:duration=<clip_dur>,asetpts=PTS-STARTPTS,
     aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,
     volume=<gain_db>dB,
     afade=t=in:st=0:d=<fade_in>,afade=t=out:st=<clip_dur-fade_out>:d=<fade_out>,
     adelay=delays=<start_ms>:all=1,
     apad=whole_dur=T,atrim=end=T[a_<id>]
```

`clip_dur` = `duration`, or `T − start` when looping, or `probe(src) − trim_in`; it is capped at `T − start`. `aformat` before the compressor matters: `sidechaincompress` needs both inputs at the same rate and layout.

#### 5.4.2 Ducking with `sidechaincompress`

`sidechaincompress` takes the music as input 0 and the key (voice) as input 1, and outputs compressed music. Its `threshold` and `makeup` are **linear** (threshold range 0.000976563..1, makeup 1..64), so dB values from the timeline are converted with `lin = 10^(dB/20)`:

| timeline | filter |
|---|---|
| `threshold_db: -30` | `threshold=0.031623` |
| `makeup_db: 0` | `makeup=1` |
| `attack_ms`, `release_ms`, `ratio`, `knee` | passed through (ms, ratio, knee) |

The voice is used twice, once in the mix and once as the key, so it is split:

```
[a_vo]asplit=2[a_vo_m][a_vo_sc0];
[a_bed][a_vo_sc0]sidechaincompress=threshold=0.031623:ratio=8:attack=20:release=400:
                 makeup=1:knee=2.82843:detection=rms:link=average[a_bed_d];
```

If one music track ducks under several tracks, their key copies are summed first with `amix=inputs=n:normalize=0`. If one voice keys several beds, `asplit` gets one output per use plus one for the mix.

Measured with the explainer settings (section 7): the music drops **11 dB** while the voice is active and returns to **0 dB** within the 1.4 s pauses. Recommended starting points: storytelling `ratio 4-6, release 600-900 ms` (slow and invisible); fast talking-head `ratio 8-10, attack 5 ms, release 250 ms`; ambience `ratio 3-6` so the room never vanishes completely.

#### 5.4.3 Mix

```
[a_vo_m][a_bed_d][a_sfx]amix=inputs=3:duration=longest:normalize=0[amixed]
```

`normalize=0` matters. The default (`normalize=1`) scales each input by 1/n, which silently changes the balance whenever the track count changes. Level is set by `loudnorm` afterwards anyway.

#### 5.4.4 Loudness: `loudnorm=I=-14:TP=-1.5:LRA=11`, two passes

-14 LUFS integrated with -1.5 dBTP is the target this project chose for vertical platforms. YouTube is widely reported to normalise playback near -14 LUFS, but none of the three platforms publishes an upload loudness requirement, so treat it as a project convention.

`loudnorm` has two modes. **Dynamic** (single pass) adapts gain continuously and, per the FFmpeg docs, "to accurately detect true peaks, the audio stream will be upsampled to 192 kHz", so always follow it with `aresample=48000` (or `-ar 48000`). **Linear** applies one constant gain, so it never pumps; it needs measurements from a first pass.

Pass 1 renders **audio only** (no video graph, so it is fast) and prints statistics:

```
ffmpeg -nostdin -i vo.wav -stream_loop -1 -i bed.wav -filter_complex "<audio graph>;
  [amixed]loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json[aout]" -map "[aout]" -f null -
```

From the JSON block that follows `[Parsed_loudnorm_…]` on stderr, read `input_i`, `input_tp`, `input_lra`, `input_thresh`, `target_offset`. Pass 2 (the real render):

```
[amixed]loudnorm=I=-14:TP=-1.5:LRA=11:measured_I=<input_i>:measured_TP=<input_tp>:
        measured_LRA=<input_lra>:measured_thresh=<input_thresh>:offset=<target_offset>:
        linear=true:print_format=json,aresample=48000,atrim=end=T[aout]
```

* `linear=true` is a request: if the constant gain needed would push true peak over `TP`, `loudnorm` falls back to dynamic. Pass 2's own JSON reports `"normalization_type"`; log it with the job.
* If pass 1 reports `input_i` of `-inf` or below -70 (a silent mix), skip `loudnorm` and pass the audio through. Normalising silence is meaningless.
* `two_pass: false` means single-pass dynamic only: about 2x faster on audio, slightly less accurate, with possible gentle pumping.
* Pass 1 and pass 2 measure the same graph; the compiler builds both from one function, so they cannot diverge.

Measured result: all five template renders landed between -14.0 and -13.8 LUFS integrated, with true peak at or below -2.5 dBTP (section 7 has every number).

#### 5.4.5 Missing-audio fallback

For a track with `required: false` whose file is missing or fails `ffprobe`:

```
anullsrc=r=48000:cl=stereo,atrim=end=T[a_<id>]
```

The graph keeps its shape: ducking still links, `amix` input count is unchanged, and the job result carries a warning (`"audio track 'vo' missing (...); replaced by silence"`). With no tracks at all, the output carries one `anullsrc` stream, because many players and upload pipelines handle a video with no audio stream poorly. `required: true` (the default) fails the job before rendering starts.

### 5.5 Subtitles: ASS karaoke and burning with `ass=`

#### 5.5.1 File header

```
[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,Inter,80,&H00FFFFFF,&H0000D4FF,&H00000000,&H7F000000,-1,0,0,0,100,100,0,0,1,6,0,2,120,192,672,1
Style: Callout,DejaVu Sans Mono,44,&H00FFFFFF,&H0000D4FF,&H26000000,&H7F000000,-1,0,0,0,100,100,0,0,3,10,0,8,120,192,288,1
```

* `PlayResX/Y` = canvas, so font sizes, margins and `\pos` are real pixels.
* `WrapStyle: 2` disables libass auto-wrapping. The compiler breaks lines itself (5.5.4), so it knows exactly which word sits on which line. Karaoke and active-word rendering depend on that.
* `ScaledBorderAndShadow: yes` makes `Outline`/`Shadow` scale with PlayRes instead of the video size.
* `YCbCr Matrix: TV.709` tells libass the video's matrix, so subtitle colours match colour-managed players.
* Colours are `&HAABBGGRR`, alpha inverted: `#FFD400` (opaque) → `&H0000D4FF`; `#00000080` (50 %) → `&H7F000000`. Bold is `-1`/`0`.

#### 5.5.2 Karaoke tags

| Tag | Behaviour (libass) | Mode |
|---|---|---|
| `{\kN}` | syllable is drawn in **SecondaryColour** until its turn, then switches instantly to **PrimaryColour**. N is in **centiseconds**. | `karaoke_fill` |
| `{\kfN}` (= `{\KN}`) | fill sweeps left→right across the syllable over N cs | `karaoke_sweep` |
| `{\koN}` | like `\k`, but the outline is hidden before the syllable's turn | not used (unreadable on busy video) |

Karaoke colours are counter-intuitive: **sung = Primary, unsung = Secondary**. So for karaoke modes the compiler writes `PrimaryColour = highlight_color` and `SecondaryColour = primary_color`, and the swap stays an internal detail of the compiler.

**Durations without drift.** Rounding each word to centiseconds independently accumulates error (40 words × up to 5 ms). Use cumulative rounding against the line start `p0`:

```
cs(t)  = round((t − p0) · 100)
lead   = cs(w_0.start)                              → "{\k<lead>}" if > 0
k_i    = cs(w_{i+1}.start) − cs(w_i.start)          (i < last; includes the gap after word i)
k_last = cs(w_last.end) − cs(w_last.start)
```

Each word then lights up within ±5 ms of its true start, however long the line is. Example (generated from `stress_test_edge_cases.json`, uppercase on):

```
Dialogue: 0,0:00:00.10,0:00:01.40,Caption,,0,0,0,,{\k34}ПРИВЕТ! {\k27}THIS\N{\k39}CAPTION {\k26}MIXES
```

#### 5.5.3 `active_word` and `word_pop` (TikTok-style)

In karaoke modes, words stay highlighted once sung. The style where **only the current word** is highlighted cannot be expressed with `\k`. It is compiled as one `Dialogue` per word: the whole page is repeated, and the active word is wrapped in inline overrides (two consecutive events from the `educational_explainer.json` render):

```
Dialogue: 0,0:00:03.10,0:00:03.46,Caption,,0,0,0,,{\1c&H00D4FF&}One:{\1c&HFFFFFF&\fscx100\fscy100} export at\N1080 by 1920.
Dialogue: 0,0:00:03.46,0:00:04.01,Caption,,0,0,0,,One: {\1c&H00D4FF&}export{\1c&HFFFFFF&\fscx100\fscy100} at\N1080 by 1920.
```

* Event *i* runs from `w_i.start` (or the page start for i = 0) to `w_{i+1}.start` (or the page end for the last word), so the events tile the page with no flicker gap.
* `\1c&HBBGGRR&` sets the primary fill colour inline; the base colour is restored after the word. The compiler always appends `\fscx100\fscy100` to the restore block, so `active_word` and `word_pop` share one code path; in `active_word` it is a no-op.
* `word_pop` adds `\fscx<pop_scale>\fscy<pop_scale>` to the active word. Because the scale changes the word's width, the line reflows a little on each word. At ≤ 115 % this reads as a "pop"; above that it reads as jitter. The schema caps `pop_scale` at 160 for that reason.

#### 5.5.4 Pagination, overflow, escaping

* **Lines**: greedy fill up to `max_chars_per_line` (counting characters, which is close enough for proportional fonts at these sizes). **Pages**: `max_lines` lines per event. Page *p* starts at its first word's start (segment start for page 0) and ends where the next page starts (segment end for the last page).
* **Overflow policy**: a single token longer than `max_chars_per_line` is split after hyphens, or hard-split with a trailing hyphen, and its time span is divided in proportion to piece length. Without this, `WrapStyle 2` lets the word run off-screen. This was seen in testing and then fixed (section 7).
* **Escaping** user text: `{` and `}` open override blocks, and `\` followed by `n`, `N` or `h` is a line break or hard space. The compiler replaces `{` `}` with full-width `｛` `｝` and inserts U+2060 (word joiner) after every `\`, so `C:\new\path` renders literally. Verified in the stress render.
* `uppercase` uses Python's Unicode-aware `str.upper()` (`ё → Ё`, `ә → Ә`, `ß → SS`).

#### 5.5.5 Burning: the `ass` filter

```
[x3]ass=filename='/work/job-123/subs.ass':fontsdir='/work/job-123/fonts',format=yuv420p[vout]
```

* `ass` (libass) options in 6.1/7.1: `filename|f`, `original_size`, `fontsdir`, `alpha`, `shaping` (auto | simple | complex). Prefer `ass` over `subtitles` for `.ass` input: it skips the subtitle decoder and honours every ASS feature.
* `shaping=complex` (HarfBuzz) is what `auto` picks when libass was built with HarfBuzz. It is needed for Arabic and Indic scripts and is harmless for Latin and Cyrillic.
* **Two levels of escaping** apply to option values inside `-filter_complex`. First escape the value (`\` → `\\`, `'` → `'\\\''`, `:` → `\:`), then quote it with `'…'` at graph level. Simplest of all: make job work directories contain only `[A-Za-z0-9/_-]`. The worker controls those paths, so it can guarantee this.

**Fonts in Docker (Linux).** libass resolves `Fontname` through fontconfig and, additionally, from `fontsdir`. Font problems in containers are almost always one of: the font is not installed, the fontconfig cache is stale, or the `Fontname` does not match the font's **family name**.

```dockerfile
FROM python:3.12-slim-trixie   # Debian 13: ffmpeg 7.1 with libass + HarfBuzz
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg fontconfig fonts-dejavu-core fonts-inter fonts-noto-core fonts-noto-color-emoji \
    && rm -rf /var/lib/apt/lists/*
# project fonts (exact families used by templates) + rebuild the cache at build time
COPY assets/fonts/ /usr/local/share/fonts/clipforge/
RUN fc-cache -f && fc-list : family | sort -u > /usr/local/share/fonts/clipforge/INSTALLED.txt
```

Rules the worker enforces:
1. Before rendering, resolve every `font_family` in the timeline with `fc-match -f '%{family}' "<family>"`. If the match is not the requested family, fail validation with a clear message ("font 'Inter' not installed; got 'DejaVu Sans'"), unless the style sets `font_file`, which is copied into the job's `fontsdir`.
2. Ship fonts with **wide Cyrillic coverage** as defaults. Inter, DejaVu and Noto Sans all cover Russian and the Kazakh letters Ә Ғ Қ Ң Ө Ұ Ү Һ І (checked with `fc-list ':charset=04d9 049b 0493'`). The stress template renders them.
3. The job's `fontsdir` is always passed, even if empty, so per-job fonts never require a cache rebuild.
4. Pin the Debian release and the `ffmpeg` package version in the image. libass and HarfBuzz versions change glyph metrics slightly, and that breaks pixel-diff tests.

Do not use a `-bookworm` base: Debian 12's `ffmpeg` package is 5.1. Debian 13 (trixie) ships FFmpeg 7.1. If you must stay on an older base, use a static build with libass (for example BtbN's or John Van Sickle's). Verify with `ffmpeg -filters | grep -E ' (ass|zoompan|xfade|loudnorm|sidechaincompress) '`.

### 5.6 Encoder settings

```
-map [vout] -map [aout]
-c:v libx264 -preset <preset> -crf <crf> -profile:v high -level:v <4.1|4.2> -pix_fmt yuv420p
-r <F> -g <round(gop_seconds·F)>
-colorspace bt709 -color_primaries bt709 -color_trc bt709 -color_range tv
[-maxrate <max>k -bufsize <2·max>k]
-c:a aac -b:a 192k -ar 48000 -ac 2
-t <T> -movflags +faststart
```

* Level 4.1 covers 1080x1920@30 and 4.2 covers @60 (rule 10).
* `-movflags +faststart` moves the `moov` atom to the front so the upload can be inspected while streaming.
* A 2 s GOP is a reasonable default; platforms re-encode anyway, so going lower only helps scrubbing in previews.
* CRF 17-19 keeps the upload close to visually lossless, so the platform's re-encode starts from a clean source. Rendered bitrates on synthetic test patterns were 3.0-4.3 Mb/s for four templates. `dark_folklore_story` was the exception: its film grain (`grain: 7`) is random per frame, and at CRF 18 the first render came out at **42.9 Mb/s**. The template now sets `max_bitrate_kbps: 16000`, and the re-render measured 16.5 Mb/s total (16.3 video; VBV allows a small overshoot of the average). Any template with grain, or real photography (usually 8-15 Mb/s at CRF 18), should set `max_bitrate_kbps`; platforms re-encode anything above roughly 20 Mb/s anyway.
* `-progress <file|pipe:1> -nostats` gives machine-readable progress (`out_time_us`, `frame`, `speed`, `progress=end`) for the worker's WebSocket events.
* With x265 add `-tag:v hvc1` so Apple players accept the MP4.

## 6. A complete compiled example

`educational_explainer.json` compiles to this graph (abridged only where two scenes are identical in form; inputs 0-3 are images, 4 is the voiceover, 5 is the looped music bed):

```
[0:v]scale=4320:7680:force_original_aspect_ratio=increase:flags=lanczos,crop=4320:7680,setsar=1[s0f];
[s0f]zoompan=z='1+(0.1)*(1-pow(1-(on/95),2))':x='max(0,min(iw-iw/zoom,(0.5+(0)*(1-pow(1-(on/95),2)))*iw-iw/zoom/2))':y='max(0,min(ih-ih/zoom,(0.5+(0)*(1-pow(1-(on/95),2)))*ih-ih/zoom/2))':d=97:s=1080x1920:fps=30,setsar=1,eq=brightness=0:contrast=1.04:saturation=1.05:gamma=1,fps=30,trim=end_frame=96,settb=AVTB,setpts=PTS-STARTPTS,scale=out_color_matrix=bt709:out_range=tv,format=yuv420p[s0];
[1:v]scale=4320:7680:force_original_aspect_ratio=increase:flags=lanczos,crop=4320:7680,setsar=1[s1f];
[s1f]zoompan=z='1.08+(0)*(on/239)':x='max(0,min(iw-iw/zoom,(0.38+(0.24)*(on/239))*iw-iw/zoom/2))':y='max(0,min(ih-ih/zoom,(0.5+(0)*(on/239))*ih-ih/zoom/2))':d=241:s=1080x1920:fps=30,setsar=1,eq=brightness=0:contrast=1.04:saturation=1.05:gamma=1,fps=30,trim=end_frame=240,settb=AVTB,setpts=PTS-STARTPTS,scale=out_color_matrix=bt709:out_range=tv,format=yuv420p[s1];
… [s2], [s3] same form …
color=c=0x101828:s=1080x1920:r=30:d=4,fps=30,trim=end_frame=120,settb=AVTB,setpts=PTS-STARTPTS,scale=out_color_matrix=bt709:out_range=tv,format=yuv420p[s4];
[s0][s1]xfade=transition=slideleft:duration=0.4:offset=2.8[x0];
[x0][s2]xfade=transition=slideleft:duration=0.4:offset=10.4[x1];
[x1][s3]xfade=transition=slideleft:duration=0.4:offset=18[x2];
[x2][s4]xfade=transition=fade:duration=0.4:offset=25.6[x3];
[x3]ass=filename='/work/job/subs.ass':fontsdir='/work/job/fonts',format=yuv420p[vout];
[4:a]atrim=start=0:duration=29.6,asetpts=PTS-STARTPTS,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,volume=0dB,apad=whole_dur=29.6,atrim=end=29.6[a_vo];
[a_vo]asplit=2[a_vo_m][a_vo_sc0];
[5:a]atrim=start=0:duration=29.6,asetpts=PTS-STARTPTS,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,volume=-8dB,afade=t=in:st=0:d=0.5,afade=t=out:st=27.6:d=2,apad=whole_dur=29.6,atrim=end=29.6[a_bed];
[a_bed][a_vo_sc0]sidechaincompress=threshold=0.031623:ratio=8:attack=20:release=400:makeup=1:knee=2.82843:detection=rms:link=average[a_bed_d];
[a_vo_m][a_bed_d]amix=inputs=2:duration=longest:normalize=0[amixed];
[amixed]loudnorm=I=-14:TP=-1.5:LRA=11:measured_I=-19.59:measured_TP=-10.00:measured_LRA=1.00:measured_thresh=-29.59:offset=0.09:linear=true:print_format=json,aresample=48000,atrim=end=29.6[aout]
```

Inputs: `-i 00_hook.png -i 01_point_ratio.png -i 02_point_fps.png -i 03_point_loudness.png -i voiceover.wav -stream_loop -1 -i light_bed.wav`. The `measured_*` values are pass 1's output for that render.

## 7. What was verified, and how

Environment: FFmpeg **6.1.1** (Ubuntu build with libass, libfreetype, libfontconfig, libfribidi, libharfbuzz), Python 3.13, Pydantic 2.13.5, jsonschema 4.26 (Draft 2020-12), 4 vCPU / 15 GB RAM, no GPU. Assets were synthetic: `testsrc2` images and clips at the aspect ratios each template needs, band-limited gated noise as a speech stand-in (2.6 s on, 1.4 s off), synthesised tones as music.

**Schema and models.** The JSON Schema (Appendix B) passes `Draft202012Validator.check_schema`. All five templates in `templates/` validate against it with 0 errors and against the Pydantic models in Appendix A. Negative cases checked during development: overlapping caption segments, a caption segment ending after the timeline, a callout longer than its scene, transitions between non-consecutive scenes, `cut` with a non-zero duration, a scene too short for its incoming and outgoing transitions, `duration_beats` without a `beat_grid`, ducking that names a missing track, and 1080p60 libx264 at level 4.1; each is rejected with a message naming the field.

**Renders.** Each template was compiled by a reference implementation of section 5 and rendered end to end with FFmpeg 6.1.1, two-pass loudness included. All five exited with code 0, produced 1080x1920 H.264 High with bt709 tags, and their container duration equals the computed `T` exactly.

| Template | fps / level | T (s) | Integrated | True peak | Total bitrate | Render time (4 vCPU) |
|---|---|---|---|---|---|---|
| `stress_test_edge_cases` | 60 / 4.2 | 10.700 | -13.8 LUFS | -6.1 dBTP | 3.07 Mb/s | ≈ 49 s |
| `educational_explainer` | 30 / 4.1 | 29.600 | -14.0 LUFS | -4.3 dBTP | 3.02 Mb/s | 63.5 s |
| `tech_repo_demo` | 60 / 4.2 | 21.900 | -14.0 LUFS | -2.5 dBTP | 3.43 Mb/s | 60.8 s |
| `travel_cinematic_broll` | 30 / 4.1 | 31.200 | -13.8 LUFS | -3.3 dBTP | 4.33 Mb/s | 33.2 s |
| `dark_folklore_story` | 30 / 4.1 | 40.000 | -14.0 LUFS | -3.8 dBTP | 16.46 Mb/s (capped; 42.9 uncapped) | 153.4 s |

Bitrates and loudness in the table are from the final renders, after the frame fix below. Loudness was measured on the output files with `ebur128=peak=true`. Where pass 2 kept `linear` normalisation, the result sits within 0.2 LU of the target; the stress test's pass-1 and pass-2 input measurements differed by 0.19 LU (-16.01 vs -15.82), which is why it lands at -13.8 rather than -14.0.

**Frame counts.** The benchmark's frame check (BENCHMARK_PLAN §8) found that timelines ending on an image scene came out one frame short (`dark_folklore_story` 1199 of 1200 frames, `stress_test_edge_cases` 641 of 642), because the `fps` filter drops `zoompan`'s last frame. After the `d = D + 1` fix in 5.2, every template re-rendered with exactly `round(T × fps)` frames: 642, 888, 1314, 936 and 1200 for the stress test, explainer, tech demo, travel and folklore templates, with loudness and bitrate unchanged.

**Visual checks** (frame strips extracted at scene midpoints and at transition midpoints): karaoke fill and sweep colours, `active_word` yellow, `word_pop` scaling, Cyrillic and Kazakh glyphs (Ә Ғ Қ Ң Ө Ұ Ү Һ І), literal `{json}` and `C:\new\path`, `blur_pad` backgrounds, `contain` bars, vignette, grade and grain, the travel dissolve, and the lowest caption pixel at about y 1248 (`composite`) and y 1260 (`tiktok`). Two defects found this way were fixed before release: a 26-character hyphenated token ran off-screen (now split, 5.5.4), and non-monospace callouts were stuck at the callout style's size (now `Callout.font_size`).

**Missing optional audio.** The stress template's voiceover file does not exist and has `required: false`; the render logged the warning and substituted `anullsrc`, and the music ducking chain still linked.

**Beat sync.** In `travel_cinematic_broll`, every scene start falls on the 100 BPM grid: beats 0, 4, 8, 10, 12, 16, 24, 32, 34, 36, 40, 44.

**Ken Burns jitter.** A 3 px white line on a 2160x3840 frame was tracked through a 5 s linear zoom 1.0→1.1 (150 frames at 30 fps), and its sub-pixel centroid was compared with the ideal path:

| `supersample` S | RMS error (px) | max error (px) | std of 2nd difference (px) |
|---|---|---|---|
| 1 | 0.275 | 0.686 | 0.755 |
| 2 | 0.143 | 0.349 | 0.399 |
| 4 | 0.074 | 0.191 | 0.187 |
| 8 | 0.043 | 0.107 | 0.107 |

Error halves with each doubling of S, as predicted in 5.2. S = 4 (the default) keeps the worst-case position error under 0.2 px; S = 8 is only worth its cost for very slow zooms on high-contrast detail.

**Ducking.** With the `educational_explainer` settings (threshold -30 dB, ratio 8, attack 20 ms, release 400 ms) the music measured 11.0-11.1 dB lower in voiced windows and returned to 0.0 dB change in the pauses.

Not verified here: rendering inside the Docker image above (no Docker daemon in the test environment); FFmpeg 7.x binaries (options were checked against the 7.1 and master `doc/filters.texi` and are unchanged for every filter used, while master adds `loudnorm` `stats_file` and an `ass` `script` option); the TikTok and YouTube pixel values against their official template images (those image files could not be downloaded in the test environment); real speech and music material.

---

## 8. Appendix A: Pydantic v2 models (normative)

`clipforge/timeline/models.py`. Requires `pydantic>=2.6`. `regex_engine="python-re"` is needed because the asset-path pattern uses a look-ahead, which the default Rust regex engine rejects.

```python
"""clipforge-pipeline timeline models (Pydantic v2).

This module is the single source of truth for the timeline format.
`Timeline.model_json_schema()` generates the JSON Schema published in TIMELINE_SPEC.md.
Cross-field rules live in `@model_validator`s and are enforced by Pydantic only
(JSON Schema cannot express them); they are listed in TIMELINE_SPEC.md section 3.
"""
from __future__ import annotations

import math
from typing import Annotated, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

# --------------------------------------------------------------------------- #
# Primitive types
# --------------------------------------------------------------------------- #
HexColor = Annotated[
    str,
    Field(
        pattern=r"^#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$",
        description="#RRGGBB or #RRGGBBAA (AA = opacity, FF = opaque).",
        examples=["#FFD400", "#00000099"],
    ),
]
Ident = Annotated[
    str,
    Field(
        pattern=r"^[a-z0-9][a-z0-9_\-]{0,63}$",
        description="Lowercase identifier, unique within its collection.",
    ),
]
Seconds = Annotated[float, Field(ge=0, le=3600, description="Seconds, >= 0.")]
PositiveSeconds = Annotated[float, Field(gt=0, le=600, description="Seconds, > 0.")]
AssetPath = Annotated[
    str,
    Field(
        min_length=1,
        max_length=1024,
        pattern=r"^(?!/)(?!.*\.\.)[^\x00]+$",
        description="Path relative to the job's asset root. No absolute paths, no '..'.",
    ),
]

XFADE_TRANSITIONS = (
    "fade", "fadeblack", "fadewhite", "fadegrays", "fadefast", "fadeslow", "dissolve",
    "wipeleft", "wiperight", "wipeup", "wipedown",
    "slideleft", "slideright", "slideup", "slidedown",
    "smoothleft", "smoothright", "smoothup", "smoothdown",
    "circleopen", "circleclose", "radial", "pixelize", "hblur", "zoomin",
    "squeezeh", "squeezev", "coverup", "coverdown", "revealup", "revealdown",
)
TransitionType = Literal[
    "cut",
    "fade", "fadeblack", "fadewhite", "fadegrays", "fadefast", "fadeslow", "dissolve",
    "wipeleft", "wiperight", "wipeup", "wipedown",
    "slideleft", "slideright", "slideup", "slidedown",
    "smoothleft", "smoothright", "smoothup", "smoothdown",
    "circleopen", "circleclose", "radial", "pixelize", "hblur", "zoomin",
    "squeezeh", "squeezev", "coverup", "coverdown", "revealup", "revealdown",
]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, regex_engine="python-re")


# --------------------------------------------------------------------------- #
# project / canvas
# --------------------------------------------------------------------------- #
class Project(Strict):
    id: Ident
    title: Annotated[str, Field(min_length=1, max_length=200)]
    description: Optional[Annotated[str, Field(max_length=2000)]] = None
    author: Optional[Annotated[str, Field(max_length=200)]] = None
    language: Annotated[str, Field(pattern=r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")] = "en"
    tags: Annotated[list[Annotated[str, Field(min_length=1, max_length=40)]], Field(max_length=20)] = []


SafeZoneProfile = Literal["composite", "tiktok", "reels", "shorts", "none"]


class Canvas(Strict):
    width: Literal[720, 1080] = 1080
    height: Literal[1280, 1920] = 1920
    fps: Literal[30, 60] = 30
    background_color: HexColor = "#000000"
    safe_zone: SafeZoneProfile = Field(
        "composite",
        description="Which UI safe-zone table drives default caption margins (TIMELINE_SPEC.md §4).",
    )
    pixel_format: Literal["yuv420p"] = "yuv420p"

    @model_validator(mode="after")
    def _vertical_9_16(self) -> "Canvas":
        if self.width * 16 != self.height * 9:
            raise ValueError("canvas must be 9:16 (1080x1920 or 720x1280)")
        return self


# --------------------------------------------------------------------------- #
# audio
# --------------------------------------------------------------------------- #
class Ducking(Strict):
    """Sidechain-compress THIS track whenever any track in `under` is active."""

    under: Annotated[list[Ident], Field(min_length=1, max_length=8)]
    threshold_db: Annotated[float, Field(ge=-60, le=0)] = -30.0
    ratio: Annotated[float, Field(ge=1, le=20)] = 8.0
    attack_ms: Annotated[float, Field(ge=0.01, le=2000)] = 20.0
    release_ms: Annotated[float, Field(ge=0.01, le=9000)] = 400.0
    makeup_db: Annotated[float, Field(ge=0, le=36)] = 0.0
    knee: Annotated[float, Field(ge=1, le=8)] = 2.82843


AudioRole = Literal["voiceover", "music", "ambient", "sfx"]


class AudioTrack(Strict):
    id: Ident
    role: AudioRole
    src: AssetPath
    start: Seconds = Field(0.0, description="Position of the clip on the OUTPUT timeline.")
    trim_in: Seconds = Field(0.0, description="Seconds skipped at the head of the source.")
    duration: Optional[PositiveSeconds] = Field(
        None, description="Clip length; null = until source ends (or timeline ends if loop)."
    )
    gain_db: Annotated[float, Field(ge=-60, le=20)] = 0.0
    fade_in: Seconds = 0.0
    fade_out: Seconds = 0.0
    loop: bool = False
    required: bool = Field(
        True,
        description="If false and the file is missing/unreadable, the track is replaced by silence "
        "(anullsrc) and a warning is attached to the job instead of failing it.",
    )
    ducking: Optional[Ducking] = None

    @model_validator(mode="after")
    def _ducking_roles(self) -> "AudioTrack":
        if self.ducking and self.role not in ("music", "ambient"):
            raise ValueError(f"audio track '{self.id}': ducking is only allowed on music/ambient tracks")
        if self.ducking and self.id in self.ducking.under:
            raise ValueError(f"audio track '{self.id}': cannot duck under itself")
        return self


# --------------------------------------------------------------------------- #
# scenes
# --------------------------------------------------------------------------- #
class Point(Strict):
    x: Annotated[float, Field(ge=0, le=1)] = 0.5
    y: Annotated[float, Field(ge=0, le=1)] = 0.5


class KenBurns(Strict):
    zoom_start: Annotated[float, Field(ge=1, le=4)] = 1.0
    zoom_end: Annotated[float, Field(ge=1, le=4)] = 1.12
    focus_start: Point = Point()
    focus_end: Point = Point()
    easing: Literal["linear", "ease_in_out", "ease_out"] = "ease_in_out"
    supersample: Literal[1, 2, 4, 6, 8] = Field(
        4,
        description="Upscale factor applied before zoompan. zoompan rounds its crop window to whole "
        "input pixels; at N x the rounding step is 1/N output pixel, which removes visible shake.",
    )


class Grade(Strict):
    brightness: Annotated[float, Field(ge=-1, le=1)] = 0.0
    contrast: Annotated[float, Field(ge=0, le=3)] = 1.0
    saturation: Annotated[float, Field(ge=0, le=3)] = 1.0
    gamma: Annotated[float, Field(ge=0.1, le=10)] = 1.0


class Vignette(Strict):
    angle: Annotated[float, Field(gt=0, le=1.5707963)] = Field(0.6283185, description="Radians; PI/5 default.")


class SceneFx(Strict):
    grade: Optional[Grade] = None
    vignette: Optional[Vignette] = None
    grain: Optional[Annotated[int, Field(ge=1, le=60)]] = Field(None, description="noise=alls strength.")


class Callout(Strict):
    """On-screen text rendered by the same ASS pass as the captions (style 'Callout')."""

    text: Annotated[str, Field(min_length=1, max_length=120)]
    start: Seconds = Field(0.0, description="Relative to the scene's start on the output timeline.")
    end: Optional[PositiveSeconds] = Field(None, description="Relative; null = scene end.")
    anchor: Annotated[int, Field(ge=1, le=9)] = Field(8, description="ASS numpad alignment.")
    x: Optional[Annotated[int, Field(ge=0, le=1080)]] = None
    y: Optional[Annotated[int, Field(ge=0, le=1920)]] = None
    monospace: bool = False
    font_size: Optional[Annotated[int, Field(ge=12, le=200)]] = Field(None, description="Overrides the callout style size.")


FitMode = Literal["cover", "contain", "blur_pad"]


class _SceneBase(Strict):
    id: Ident
    duration: Optional[PositiveSeconds] = Field(None, description="Exactly one of duration / duration_beats.")
    duration_beats: Optional[Annotated[float, Field(gt=0, le=512)]] = None
    fit: FitMode = "cover"
    fx: Optional[SceneFx] = None
    callouts: Annotated[list[Callout], Field(max_length=20)] = []

    @model_validator(mode="after")
    def _one_duration(self):
        if (self.duration is None) == (self.duration_beats is None):
            raise ValueError(f"scene '{self.id}': set exactly one of duration / duration_beats")
        return self


class ImageScene(_SceneBase):
    type: Literal["image"]
    src: AssetPath
    motion: Optional[KenBurns] = KenBurns()


class VideoScene(_SceneBase):
    type: Literal["video"]
    src: AssetPath
    trim_in: Seconds = 0.0
    speed: Annotated[float, Field(ge=0.25, le=4)] = 1.0
    loop_if_short: bool = Field(True, description="Loop the clip if it is shorter than the scene; else freeze last frame.")


class ColorScene(_SceneBase):
    type: Literal["color"]
    color: HexColor = "#000000"


Scene = Annotated[Union[ImageScene, VideoScene, ColorScene], Field(discriminator="type")]


class Transition(Strict):
    from_scene: Ident
    to_scene: Ident
    type: TransitionType = "fade"
    duration: Annotated[float, Field(ge=0, le=5)] = 0.5


class BeatGrid(Strict):
    bpm: Annotated[float, Field(ge=40, le=240)]
    offset: Seconds = Field(0.0, description="Output time of beat 0.")


# --------------------------------------------------------------------------- #
# subtitles
# --------------------------------------------------------------------------- #
class SubtitleStyle(Strict):
    font_family: Annotated[str, Field(min_length=1, max_length=100)] = "Inter"
    font_file: Optional[AssetPath] = Field(None, description="Optional font file shipped with the job (copied into fontsdir).")
    font_size: Annotated[int, Field(ge=12, le=200)] = 76
    bold: bool = True
    italic: bool = False
    uppercase: bool = False
    letter_spacing: Annotated[float, Field(ge=-10, le=40)] = 0.0
    primary_color: HexColor = Field("#FFFFFF", description="Base text colour (unsung / inactive words).")
    highlight_color: HexColor = Field("#FFD400", description="Active or already-sung word colour.")
    outline_color: HexColor = "#000000"
    shadow_color: HexColor = "#00000080"
    outline: Annotated[float, Field(ge=0, le=20)] = 6.0
    shadow: Annotated[float, Field(ge=0, le=20)] = 0.0
    box: bool = Field(False, description="Opaque box behind text (ASS BorderStyle=3); box uses outline_color.")
    alignment: Annotated[int, Field(ge=1, le=9)] = 2
    margin_l: Optional[Annotated[int, Field(ge=0, le=1080)]] = None
    margin_r: Optional[Annotated[int, Field(ge=0, le=1080)]] = None
    margin_v: Optional[Annotated[int, Field(ge=0, le=1920)]] = None
    max_chars_per_line: Annotated[int, Field(ge=6, le=60)] = 18
    max_lines: Literal[1, 2, 3] = 2
    pop_scale: Annotated[int, Field(ge=100, le=160)] = 112


class Word(Strict):
    text: Annotated[str, Field(min_length=1, max_length=64)]
    start: Seconds
    end: PositiveSeconds


class SubtitleSegment(Strict):
    start: Seconds
    end: PositiveSeconds
    words: Annotated[list[Word], Field(min_length=1, max_length=40)]

    @model_validator(mode="after")
    def _words_inside(self) -> "SubtitleSegment":
        if self.end <= self.start:
            raise ValueError("segment end must be after start")
        prev_end = self.start
        for w in self.words:
            if w.end <= w.start:
                raise ValueError(f"word '{w.text}': end must be after start")
            if w.start < prev_end - 1e-6 or w.end > self.end + 1e-6:
                raise ValueError(f"word '{w.text}' overlaps the previous word or leaves its segment")
            prev_end = w.end
        return self


SubtitleMode = Literal["karaoke_fill", "karaoke_sweep", "active_word", "word_pop", "static"]


class Subtitles(Strict):
    enabled: bool = True
    mode: SubtitleMode = "active_word"
    source: Literal["inline", "file"] = "inline"
    file: Optional[AssetPath] = Field(None, description="'.ass' (burned as-is) or '.words.json' (list of segments).")
    style: SubtitleStyle = SubtitleStyle()
    callout_style: Optional[SubtitleStyle] = None
    segments: Annotated[list[SubtitleSegment], Field(max_length=2000)] = []

    @model_validator(mode="after")
    def _source(self) -> "Subtitles":
        if self.source == "file" and not self.file:
            raise ValueError("subtitles.source='file' requires subtitles.file")
        if self.source == "inline" and self.file:
            raise ValueError("subtitles.file is only used with source='file'")
        last = -1.0
        for s in self.segments:
            if s.start < last - 1e-6:
                raise ValueError("subtitle segments must be sorted and non-overlapping")
            last = s.end
        return self


# --------------------------------------------------------------------------- #
# export
# --------------------------------------------------------------------------- #
class Loudness(Strict):
    integrated_lufs: Annotated[float, Field(ge=-70, le=-5)] = -14.0
    true_peak_dbtp: Annotated[float, Field(ge=-9, le=0)] = -1.5
    lra: Annotated[float, Field(ge=1, le=50)] = 11.0
    two_pass: bool = True


class ExportPreset(Strict):
    name: Annotated[str, Field(min_length=1, max_length=64)] = "vertical_1080p"
    container: Literal["mp4", "mov"] = "mp4"
    video_codec: Literal["libx264", "libx265"] = "libx264"
    crf: Annotated[int, Field(ge=0, le=51)] = 18
    preset: Literal["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"] = "medium"
    profile: Literal["high", "main"] = "high"
    level: Literal["4.0", "4.1", "4.2", "5.0", "5.1"] = "4.2"
    max_bitrate_kbps: Optional[Annotated[int, Field(ge=1000, le=100000)]] = None
    gop_seconds: Annotated[float, Field(gt=0, le=10)] = 2.0
    audio_codec: Literal["aac"] = "aac"
    audio_bitrate_kbps: Literal[128, 160, 192, 256, 320] = 192
    sample_rate: Literal[44100, 48000] = 48000
    loudness: Loudness = Loudness()
    faststart: bool = True


# --------------------------------------------------------------------------- #
# root
# --------------------------------------------------------------------------- #
class Timeline(Strict):
    schema_version: Literal["1.0"] = "1.0"
    project: Project
    canvas: Canvas = Canvas()
    beat_grid: Optional[BeatGrid] = None
    audio_tracks: Annotated[list[AudioTrack], Field(max_length=16)] = []
    scenes: Annotated[list[Scene], Field(min_length=1, max_length=500)]
    transitions: Annotated[list[Transition], Field(max_length=499)] = []
    subtitles: Optional[Subtitles] = None
    export_preset: ExportPreset = ExportPreset()

    # ---- derived values -------------------------------------------------- #
    def frame(self) -> float:
        return 1.0 / self.canvas.fps

    def q(self, t: float) -> float:
        """Quantise seconds to the frame grid."""
        return round(t * self.canvas.fps) / self.canvas.fps

    def scene_durations(self) -> list[float]:
        out = []
        for s in self.scenes:
            d = s.duration if s.duration is not None else s.duration_beats * 60.0 / self.beat_grid.bpm
            out.append(self.q(d))
        return out

    def transition_durations(self) -> list[float]:
        """t[k] = overlap between scene k and k+1 (0 for a cut / missing entry)."""
        by_pair = {(t.from_scene, t.to_scene): t for t in self.transitions}
        out = []
        for a, b in zip(self.scenes, self.scenes[1:]):
            t = by_pair.get((a.id, b.id))
            out.append(0.0 if t is None or t.type == "cut" else self.q(t.duration))
        return out

    def scene_starts(self) -> list[float]:
        """S_k on the output timeline = sum_{i<k} (d_i - t_i)."""
        d, t = self.scene_durations(), self.transition_durations()
        starts, acc = [], 0.0
        for k in range(len(d)):
            starts.append(acc)
            if k < len(t):
                acc += d[k] - t[k]
        return starts

    def xfade_offsets(self) -> list[float]:
        """offset_k = sum_{i<=k} d_i - sum_{i<=k} t_i  (start of transition k on the output timeline)."""
        d, t = self.scene_durations(), self.transition_durations()
        return [sum(d[: k + 1]) - sum(t[: k + 1]) for k in range(len(t))]

    def total_duration(self) -> float:
        d, t = self.scene_durations(), self.transition_durations()
        return sum(d) - sum(t)

    # ---- cross-field rules ------------------------------------------------ #
    @model_validator(mode="after")
    def _cross_checks(self) -> "Timeline":
        fps = self.canvas.fps
        one_frame = 1.0 / fps

        scene_ids = [s.id for s in self.scenes]
        if len(set(scene_ids)) != len(scene_ids):
            raise ValueError("scene ids must be unique")
        track_ids = [a.id for a in self.audio_tracks]
        if len(set(track_ids)) != len(track_ids):
            raise ValueError("audio track ids must be unique")

        if any(s.duration_beats is not None for s in self.scenes) and self.beat_grid is None:
            raise ValueError("scenes use duration_beats but beat_grid is missing")

        for a in self.audio_tracks:
            if a.ducking:
                for ref in a.ducking.under:
                    if ref not in track_ids:
                        raise ValueError(f"audio track '{a.id}' ducks under unknown track '{ref}'")
            if a.fade_in + a.fade_out > (a.duration or math.inf):
                raise ValueError(f"audio track '{a.id}': fades longer than the clip")

        index = {sid: i for i, sid in enumerate(scene_ids)}
        seen = set()
        for tr in self.transitions:
            if tr.from_scene not in index or tr.to_scene not in index:
                raise ValueError(f"transition {tr.from_scene}->{tr.to_scene}: unknown scene")
            if index[tr.to_scene] != index[tr.from_scene] + 1:
                raise ValueError(f"transition {tr.from_scene}->{tr.to_scene}: scenes must be consecutive")
            if (tr.from_scene, tr.to_scene) in seen:
                raise ValueError(f"duplicate transition {tr.from_scene}->{tr.to_scene}")
            seen.add((tr.from_scene, tr.to_scene))
            if tr.type == "cut" and tr.duration != 0:
                raise ValueError(f"transition {tr.from_scene}->{tr.to_scene}: a cut must have duration 0")
            if tr.type != "cut" and tr.duration < one_frame:
                raise ValueError(f"transition {tr.from_scene}->{tr.to_scene}: duration must be >= 1 frame")

        d, t = self.scene_durations(), self.transition_durations()
        for k, dk in enumerate(d):
            if dk < one_frame:
                raise ValueError(f"scene '{scene_ids[k]}' is shorter than one frame")
            t_in = t[k - 1] if k > 0 else 0.0
            t_out = t[k] if k < len(t) else 0.0
            # each scene must keep >= 1 frame that is not shared with a neighbour
            if t_in + t_out > dk - one_frame + 1e-9:
                raise ValueError(
                    f"scene '{scene_ids[k]}' ({dk:.3f}s) is too short for its transitions "
                    f"({t_in:.3f}s in + {t_out:.3f}s out)"
                )

        if self.export_preset.video_codec == "libx264":
            # H.264 MaxMBPS: 1080x1920 = 8160 macroblocks. L4.0/4.1 -> 245760 MB/s -> 30.1 fps max.
            if self.canvas.width == 1080 and fps == 60 and self.export_preset.level in ("4.0", "4.1"):
                raise ValueError("1080x1920@60 needs H.264 level >= 4.2")

        total = self.total_duration()
        if self.subtitles:
            for seg in self.subtitles.segments:
                if seg.end > total + one_frame:
                    raise ValueError(f"subtitle segment ending at {seg.end}s is past the timeline end {total:.3f}s")
        for k, s in enumerate(self.scenes):
            for c in s.callouts:
                if c.end is not None and c.end <= c.start:
                    raise ValueError(f"scene '{s.id}': callout end must be after start")
                if (c.end or d[k]) > d[k] + 1e-6:
                    raise ValueError(f"scene '{s.id}': callout runs past the scene")
        return self


def json_schema() -> dict:
    schema = Timeline.model_json_schema()
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://github.com/clipforge-pipeline/clipforge-pipeline/schema/timeline-1.0.json",
        **schema,
    }
```

## 9. Appendix B: JSON Schema (generated)

Generated with `json.dumps(json_schema(), indent=2)` from Appendix A. Do not edit by hand; regenerate in CI and fail the build on a diff. Publish it as `schema/timeline-1.0.schema.json` and reference it from templates with `"$schema"` only in editor configs (the root model forbids extra keys).

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://github.com/clipforge-pipeline/clipforge-pipeline/schema/timeline-1.0.json",
  "$defs": {
    "AudioTrack": {
      "additionalProperties": false,
      "properties": {
        "id": {
          "description": "Lowercase identifier, unique within its collection.",
          "pattern": "^[a-z0-9][a-z0-9_\\-]{0,63}$",
          "title": "Id",
          "type": "string"
        },
        "role": {
          "enum": [
            "voiceover",
            "music",
            "ambient",
            "sfx"
          ],
          "title": "Role",
          "type": "string"
        },
        "src": {
          "description": "Path relative to the job's asset root. No absolute paths, no '..'.",
          "maxLength": 1024,
          "minLength": 1,
          "pattern": "^(?!/)(?!.*\\.\\.)[^\\x00]+$",
          "title": "Src",
          "type": "string"
        },
        "start": {
          "default": 0.0,
          "description": "Position of the clip on the OUTPUT timeline.",
          "maximum": 3600,
          "minimum": 0,
          "title": "Start",
          "type": "number"
        },
        "trim_in": {
          "default": 0.0,
          "description": "Seconds skipped at the head of the source.",
          "maximum": 3600,
          "minimum": 0,
          "title": "Trim In",
          "type": "number"
        },
        "duration": {
          "anyOf": [
            {
              "description": "Seconds, > 0.",
              "exclusiveMinimum": 0,
              "maximum": 600,
              "type": "number"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Clip length; null = until source ends (or timeline ends if loop).",
          "title": "Duration"
        },
        "gain_db": {
          "default": 0.0,
          "maximum": 20,
          "minimum": -60,
          "title": "Gain Db",
          "type": "number"
        },
        "fade_in": {
          "default": 0.0,
          "description": "Seconds, >= 0.",
          "maximum": 3600,
          "minimum": 0,
          "title": "Fade In",
          "type": "number"
        },
        "fade_out": {
          "default": 0.0,
          "description": "Seconds, >= 0.",
          "maximum": 3600,
          "minimum": 0,
          "title": "Fade Out",
          "type": "number"
        },
        "loop": {
          "default": false,
          "title": "Loop",
          "type": "boolean"
        },
        "required": {
          "default": true,
          "description": "If false and the file is missing/unreadable, the track is replaced by silence (anullsrc) and a warning is attached to the job instead of failing it.",
          "title": "Required",
          "type": "boolean"
        },
        "ducking": {
          "anyOf": [
            {
              "$ref": "#/$defs/Ducking"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        }
      },
      "required": [
        "id",
        "role",
        "src"
      ],
      "title": "AudioTrack",
      "type": "object"
    },
    "BeatGrid": {
      "additionalProperties": false,
      "properties": {
        "bpm": {
          "maximum": 240,
          "minimum": 40,
          "title": "Bpm",
          "type": "number"
        },
        "offset": {
          "default": 0.0,
          "description": "Output time of beat 0.",
          "maximum": 3600,
          "minimum": 0,
          "title": "Offset",
          "type": "number"
        }
      },
      "required": [
        "bpm"
      ],
      "title": "BeatGrid",
      "type": "object"
    },
    "Callout": {
      "additionalProperties": false,
      "description": "On-screen text rendered by the same ASS pass as the captions (style 'Callout').",
      "properties": {
        "text": {
          "maxLength": 120,
          "minLength": 1,
          "title": "Text",
          "type": "string"
        },
        "start": {
          "default": 0.0,
          "description": "Relative to the scene's start on the output timeline.",
          "maximum": 3600,
          "minimum": 0,
          "title": "Start",
          "type": "number"
        },
        "end": {
          "anyOf": [
            {
              "description": "Seconds, > 0.",
              "exclusiveMinimum": 0,
              "maximum": 600,
              "type": "number"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Relative; null = scene end.",
          "title": "End"
        },
        "anchor": {
          "default": 8,
          "description": "ASS numpad alignment.",
          "maximum": 9,
          "minimum": 1,
          "title": "Anchor",
          "type": "integer"
        },
        "x": {
          "anyOf": [
            {
              "maximum": 1080,
              "minimum": 0,
              "type": "integer"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "X"
        },
        "y": {
          "anyOf": [
            {
              "maximum": 1920,
              "minimum": 0,
              "type": "integer"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Y"
        },
        "monospace": {
          "default": false,
          "title": "Monospace",
          "type": "boolean"
        },
        "font_size": {
          "anyOf": [
            {
              "maximum": 200,
              "minimum": 12,
              "type": "integer"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Overrides the callout style size.",
          "title": "Font Size"
        }
      },
      "required": [
        "text"
      ],
      "title": "Callout",
      "type": "object"
    },
    "Canvas": {
      "additionalProperties": false,
      "properties": {
        "width": {
          "default": 1080,
          "enum": [
            720,
            1080
          ],
          "title": "Width",
          "type": "integer"
        },
        "height": {
          "default": 1920,
          "enum": [
            1280,
            1920
          ],
          "title": "Height",
          "type": "integer"
        },
        "fps": {
          "default": 30,
          "enum": [
            30,
            60
          ],
          "title": "Fps",
          "type": "integer"
        },
        "background_color": {
          "default": "#000000",
          "description": "#RRGGBB or #RRGGBBAA (AA = opacity, FF = opaque).",
          "examples": [
            "#FFD400",
            "#00000099"
          ],
          "pattern": "^#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$",
          "title": "Background Color",
          "type": "string"
        },
        "safe_zone": {
          "default": "composite",
          "description": "Which UI safe-zone table drives default caption margins (TIMELINE_SPEC.md §4).",
          "enum": [
            "composite",
            "tiktok",
            "reels",
            "shorts",
            "none"
          ],
          "title": "Safe Zone",
          "type": "string"
        },
        "pixel_format": {
          "const": "yuv420p",
          "default": "yuv420p",
          "title": "Pixel Format",
          "type": "string"
        }
      },
      "title": "Canvas",
      "type": "object"
    },
    "ColorScene": {
      "additionalProperties": false,
      "properties": {
        "id": {
          "description": "Lowercase identifier, unique within its collection.",
          "pattern": "^[a-z0-9][a-z0-9_\\-]{0,63}$",
          "title": "Id",
          "type": "string"
        },
        "duration": {
          "anyOf": [
            {
              "description": "Seconds, > 0.",
              "exclusiveMinimum": 0,
              "maximum": 600,
              "type": "number"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Exactly one of duration / duration_beats.",
          "title": "Duration"
        },
        "duration_beats": {
          "anyOf": [
            {
              "exclusiveMinimum": 0,
              "maximum": 512,
              "type": "number"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Duration Beats"
        },
        "fit": {
          "default": "cover",
          "enum": [
            "cover",
            "contain",
            "blur_pad"
          ],
          "title": "Fit",
          "type": "string"
        },
        "fx": {
          "anyOf": [
            {
              "$ref": "#/$defs/SceneFx"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        },
        "callouts": {
          "default": [],
          "items": {
            "$ref": "#/$defs/Callout"
          },
          "maxItems": 20,
          "title": "Callouts",
          "type": "array"
        },
        "type": {
          "const": "color",
          "title": "Type",
          "type": "string"
        },
        "color": {
          "default": "#000000",
          "description": "#RRGGBB or #RRGGBBAA (AA = opacity, FF = opaque).",
          "examples": [
            "#FFD400",
            "#00000099"
          ],
          "pattern": "^#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$",
          "title": "Color",
          "type": "string"
        }
      },
      "required": [
        "id",
        "type"
      ],
      "title": "ColorScene",
      "type": "object"
    },
    "Ducking": {
      "additionalProperties": false,
      "description": "Sidechain-compress THIS track whenever any track in `under` is active.",
      "properties": {
        "under": {
          "items": {
            "description": "Lowercase identifier, unique within its collection.",
            "pattern": "^[a-z0-9][a-z0-9_\\-]{0,63}$",
            "type": "string"
          },
          "maxItems": 8,
          "minItems": 1,
          "title": "Under",
          "type": "array"
        },
        "threshold_db": {
          "default": -30.0,
          "maximum": 0,
          "minimum": -60,
          "title": "Threshold Db",
          "type": "number"
        },
        "ratio": {
          "default": 8.0,
          "maximum": 20,
          "minimum": 1,
          "title": "Ratio",
          "type": "number"
        },
        "attack_ms": {
          "default": 20.0,
          "maximum": 2000,
          "minimum": 0.01,
          "title": "Attack Ms",
          "type": "number"
        },
        "release_ms": {
          "default": 400.0,
          "maximum": 9000,
          "minimum": 0.01,
          "title": "Release Ms",
          "type": "number"
        },
        "makeup_db": {
          "default": 0.0,
          "maximum": 36,
          "minimum": 0,
          "title": "Makeup Db",
          "type": "number"
        },
        "knee": {
          "default": 2.82843,
          "maximum": 8,
          "minimum": 1,
          "title": "Knee",
          "type": "number"
        }
      },
      "required": [
        "under"
      ],
      "title": "Ducking",
      "type": "object"
    },
    "ExportPreset": {
      "additionalProperties": false,
      "properties": {
        "name": {
          "default": "vertical_1080p",
          "maxLength": 64,
          "minLength": 1,
          "title": "Name",
          "type": "string"
        },
        "container": {
          "default": "mp4",
          "enum": [
            "mp4",
            "mov"
          ],
          "title": "Container",
          "type": "string"
        },
        "video_codec": {
          "default": "libx264",
          "enum": [
            "libx264",
            "libx265"
          ],
          "title": "Video Codec",
          "type": "string"
        },
        "crf": {
          "default": 18,
          "maximum": 51,
          "minimum": 0,
          "title": "Crf",
          "type": "integer"
        },
        "preset": {
          "default": "medium",
          "enum": [
            "ultrafast",
            "superfast",
            "veryfast",
            "faster",
            "fast",
            "medium",
            "slow",
            "slower",
            "veryslow"
          ],
          "title": "Preset",
          "type": "string"
        },
        "profile": {
          "default": "high",
          "enum": [
            "high",
            "main"
          ],
          "title": "Profile",
          "type": "string"
        },
        "level": {
          "default": "4.2",
          "enum": [
            "4.0",
            "4.1",
            "4.2",
            "5.0",
            "5.1"
          ],
          "title": "Level",
          "type": "string"
        },
        "max_bitrate_kbps": {
          "anyOf": [
            {
              "maximum": 100000,
              "minimum": 1000,
              "type": "integer"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Max Bitrate Kbps"
        },
        "gop_seconds": {
          "default": 2.0,
          "exclusiveMinimum": 0,
          "maximum": 10,
          "title": "Gop Seconds",
          "type": "number"
        },
        "audio_codec": {
          "const": "aac",
          "default": "aac",
          "title": "Audio Codec",
          "type": "string"
        },
        "audio_bitrate_kbps": {
          "default": 192,
          "enum": [
            128,
            160,
            192,
            256,
            320
          ],
          "title": "Audio Bitrate Kbps",
          "type": "integer"
        },
        "sample_rate": {
          "default": 48000,
          "enum": [
            44100,
            48000
          ],
          "title": "Sample Rate",
          "type": "integer"
        },
        "loudness": {
          "$ref": "#/$defs/Loudness",
          "default": {
            "integrated_lufs": -14.0,
            "true_peak_dbtp": -1.5,
            "lra": 11.0,
            "two_pass": true
          }
        },
        "faststart": {
          "default": true,
          "title": "Faststart",
          "type": "boolean"
        }
      },
      "title": "ExportPreset",
      "type": "object"
    },
    "Grade": {
      "additionalProperties": false,
      "properties": {
        "brightness": {
          "default": 0.0,
          "maximum": 1,
          "minimum": -1,
          "title": "Brightness",
          "type": "number"
        },
        "contrast": {
          "default": 1.0,
          "maximum": 3,
          "minimum": 0,
          "title": "Contrast",
          "type": "number"
        },
        "saturation": {
          "default": 1.0,
          "maximum": 3,
          "minimum": 0,
          "title": "Saturation",
          "type": "number"
        },
        "gamma": {
          "default": 1.0,
          "maximum": 10,
          "minimum": 0.1,
          "title": "Gamma",
          "type": "number"
        }
      },
      "title": "Grade",
      "type": "object"
    },
    "ImageScene": {
      "additionalProperties": false,
      "properties": {
        "id": {
          "description": "Lowercase identifier, unique within its collection.",
          "pattern": "^[a-z0-9][a-z0-9_\\-]{0,63}$",
          "title": "Id",
          "type": "string"
        },
        "duration": {
          "anyOf": [
            {
              "description": "Seconds, > 0.",
              "exclusiveMinimum": 0,
              "maximum": 600,
              "type": "number"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Exactly one of duration / duration_beats.",
          "title": "Duration"
        },
        "duration_beats": {
          "anyOf": [
            {
              "exclusiveMinimum": 0,
              "maximum": 512,
              "type": "number"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Duration Beats"
        },
        "fit": {
          "default": "cover",
          "enum": [
            "cover",
            "contain",
            "blur_pad"
          ],
          "title": "Fit",
          "type": "string"
        },
        "fx": {
          "anyOf": [
            {
              "$ref": "#/$defs/SceneFx"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        },
        "callouts": {
          "default": [],
          "items": {
            "$ref": "#/$defs/Callout"
          },
          "maxItems": 20,
          "title": "Callouts",
          "type": "array"
        },
        "type": {
          "const": "image",
          "title": "Type",
          "type": "string"
        },
        "src": {
          "description": "Path relative to the job's asset root. No absolute paths, no '..'.",
          "maxLength": 1024,
          "minLength": 1,
          "pattern": "^(?!/)(?!.*\\.\\.)[^\\x00]+$",
          "title": "Src",
          "type": "string"
        },
        "motion": {
          "anyOf": [
            {
              "$ref": "#/$defs/KenBurns"
            },
            {
              "type": "null"
            }
          ],
          "default": {
            "zoom_start": 1.0,
            "zoom_end": 1.12,
            "focus_start": {
              "x": 0.5,
              "y": 0.5
            },
            "focus_end": {
              "x": 0.5,
              "y": 0.5
            },
            "easing": "ease_in_out",
            "supersample": 4
          }
        }
      },
      "required": [
        "id",
        "type",
        "src"
      ],
      "title": "ImageScene",
      "type": "object"
    },
    "KenBurns": {
      "additionalProperties": false,
      "properties": {
        "zoom_start": {
          "default": 1.0,
          "maximum": 4,
          "minimum": 1,
          "title": "Zoom Start",
          "type": "number"
        },
        "zoom_end": {
          "default": 1.12,
          "maximum": 4,
          "minimum": 1,
          "title": "Zoom End",
          "type": "number"
        },
        "focus_start": {
          "$ref": "#/$defs/Point",
          "default": {
            "x": 0.5,
            "y": 0.5
          }
        },
        "focus_end": {
          "$ref": "#/$defs/Point",
          "default": {
            "x": 0.5,
            "y": 0.5
          }
        },
        "easing": {
          "default": "ease_in_out",
          "enum": [
            "linear",
            "ease_in_out",
            "ease_out"
          ],
          "title": "Easing",
          "type": "string"
        },
        "supersample": {
          "default": 4,
          "description": "Upscale factor applied before zoompan. zoompan rounds its crop window to whole input pixels; at N x the rounding step is 1/N output pixel, which removes visible shake.",
          "enum": [
            1,
            2,
            4,
            6,
            8
          ],
          "title": "Supersample",
          "type": "integer"
        }
      },
      "title": "KenBurns",
      "type": "object"
    },
    "Loudness": {
      "additionalProperties": false,
      "properties": {
        "integrated_lufs": {
          "default": -14.0,
          "maximum": -5,
          "minimum": -70,
          "title": "Integrated Lufs",
          "type": "number"
        },
        "true_peak_dbtp": {
          "default": -1.5,
          "maximum": 0,
          "minimum": -9,
          "title": "True Peak Dbtp",
          "type": "number"
        },
        "lra": {
          "default": 11.0,
          "maximum": 50,
          "minimum": 1,
          "title": "Lra",
          "type": "number"
        },
        "two_pass": {
          "default": true,
          "title": "Two Pass",
          "type": "boolean"
        }
      },
      "title": "Loudness",
      "type": "object"
    },
    "Point": {
      "additionalProperties": false,
      "properties": {
        "x": {
          "default": 0.5,
          "maximum": 1,
          "minimum": 0,
          "title": "X",
          "type": "number"
        },
        "y": {
          "default": 0.5,
          "maximum": 1,
          "minimum": 0,
          "title": "Y",
          "type": "number"
        }
      },
      "title": "Point",
      "type": "object"
    },
    "Project": {
      "additionalProperties": false,
      "properties": {
        "id": {
          "description": "Lowercase identifier, unique within its collection.",
          "pattern": "^[a-z0-9][a-z0-9_\\-]{0,63}$",
          "title": "Id",
          "type": "string"
        },
        "title": {
          "maxLength": 200,
          "minLength": 1,
          "title": "Title",
          "type": "string"
        },
        "description": {
          "anyOf": [
            {
              "maxLength": 2000,
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Description"
        },
        "author": {
          "anyOf": [
            {
              "maxLength": 200,
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Author"
        },
        "language": {
          "default": "en",
          "pattern": "^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$",
          "title": "Language",
          "type": "string"
        },
        "tags": {
          "default": [],
          "items": {
            "maxLength": 40,
            "minLength": 1,
            "type": "string"
          },
          "maxItems": 20,
          "title": "Tags",
          "type": "array"
        }
      },
      "required": [
        "id",
        "title"
      ],
      "title": "Project",
      "type": "object"
    },
    "SceneFx": {
      "additionalProperties": false,
      "properties": {
        "grade": {
          "anyOf": [
            {
              "$ref": "#/$defs/Grade"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        },
        "vignette": {
          "anyOf": [
            {
              "$ref": "#/$defs/Vignette"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        },
        "grain": {
          "anyOf": [
            {
              "maximum": 60,
              "minimum": 1,
              "type": "integer"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "noise=alls strength.",
          "title": "Grain"
        }
      },
      "title": "SceneFx",
      "type": "object"
    },
    "SubtitleSegment": {
      "additionalProperties": false,
      "properties": {
        "start": {
          "description": "Seconds, >= 0.",
          "maximum": 3600,
          "minimum": 0,
          "title": "Start",
          "type": "number"
        },
        "end": {
          "description": "Seconds, > 0.",
          "exclusiveMinimum": 0,
          "maximum": 600,
          "title": "End",
          "type": "number"
        },
        "words": {
          "items": {
            "$ref": "#/$defs/Word"
          },
          "maxItems": 40,
          "minItems": 1,
          "title": "Words",
          "type": "array"
        }
      },
      "required": [
        "start",
        "end",
        "words"
      ],
      "title": "SubtitleSegment",
      "type": "object"
    },
    "SubtitleStyle": {
      "additionalProperties": false,
      "properties": {
        "font_family": {
          "default": "Inter",
          "maxLength": 100,
          "minLength": 1,
          "title": "Font Family",
          "type": "string"
        },
        "font_file": {
          "anyOf": [
            {
              "description": "Path relative to the job's asset root. No absolute paths, no '..'.",
              "maxLength": 1024,
              "minLength": 1,
              "pattern": "^(?!/)(?!.*\\.\\.)[^\\x00]+$",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Optional font file shipped with the job (copied into fontsdir).",
          "title": "Font File"
        },
        "font_size": {
          "default": 76,
          "maximum": 200,
          "minimum": 12,
          "title": "Font Size",
          "type": "integer"
        },
        "bold": {
          "default": true,
          "title": "Bold",
          "type": "boolean"
        },
        "italic": {
          "default": false,
          "title": "Italic",
          "type": "boolean"
        },
        "uppercase": {
          "default": false,
          "title": "Uppercase",
          "type": "boolean"
        },
        "letter_spacing": {
          "default": 0.0,
          "maximum": 40,
          "minimum": -10,
          "title": "Letter Spacing",
          "type": "number"
        },
        "primary_color": {
          "default": "#FFFFFF",
          "description": "Base text colour (unsung / inactive words).",
          "examples": [
            "#FFD400",
            "#00000099"
          ],
          "pattern": "^#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$",
          "title": "Primary Color",
          "type": "string"
        },
        "highlight_color": {
          "default": "#FFD400",
          "description": "Active or already-sung word colour.",
          "examples": [
            "#FFD400",
            "#00000099"
          ],
          "pattern": "^#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$",
          "title": "Highlight Color",
          "type": "string"
        },
        "outline_color": {
          "default": "#000000",
          "description": "#RRGGBB or #RRGGBBAA (AA = opacity, FF = opaque).",
          "examples": [
            "#FFD400",
            "#00000099"
          ],
          "pattern": "^#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$",
          "title": "Outline Color",
          "type": "string"
        },
        "shadow_color": {
          "default": "#00000080",
          "description": "#RRGGBB or #RRGGBBAA (AA = opacity, FF = opaque).",
          "examples": [
            "#FFD400",
            "#00000099"
          ],
          "pattern": "^#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$",
          "title": "Shadow Color",
          "type": "string"
        },
        "outline": {
          "default": 6.0,
          "maximum": 20,
          "minimum": 0,
          "title": "Outline",
          "type": "number"
        },
        "shadow": {
          "default": 0.0,
          "maximum": 20,
          "minimum": 0,
          "title": "Shadow",
          "type": "number"
        },
        "box": {
          "default": false,
          "description": "Opaque box behind text (ASS BorderStyle=3); box uses outline_color.",
          "title": "Box",
          "type": "boolean"
        },
        "alignment": {
          "default": 2,
          "maximum": 9,
          "minimum": 1,
          "title": "Alignment",
          "type": "integer"
        },
        "margin_l": {
          "anyOf": [
            {
              "maximum": 1080,
              "minimum": 0,
              "type": "integer"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Margin L"
        },
        "margin_r": {
          "anyOf": [
            {
              "maximum": 1080,
              "minimum": 0,
              "type": "integer"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Margin R"
        },
        "margin_v": {
          "anyOf": [
            {
              "maximum": 1920,
              "minimum": 0,
              "type": "integer"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Margin V"
        },
        "max_chars_per_line": {
          "default": 18,
          "maximum": 60,
          "minimum": 6,
          "title": "Max Chars Per Line",
          "type": "integer"
        },
        "max_lines": {
          "default": 2,
          "enum": [
            1,
            2,
            3
          ],
          "title": "Max Lines",
          "type": "integer"
        },
        "pop_scale": {
          "default": 112,
          "maximum": 160,
          "minimum": 100,
          "title": "Pop Scale",
          "type": "integer"
        }
      },
      "title": "SubtitleStyle",
      "type": "object"
    },
    "Subtitles": {
      "additionalProperties": false,
      "properties": {
        "enabled": {
          "default": true,
          "title": "Enabled",
          "type": "boolean"
        },
        "mode": {
          "default": "active_word",
          "enum": [
            "karaoke_fill",
            "karaoke_sweep",
            "active_word",
            "word_pop",
            "static"
          ],
          "title": "Mode",
          "type": "string"
        },
        "source": {
          "default": "inline",
          "enum": [
            "inline",
            "file"
          ],
          "title": "Source",
          "type": "string"
        },
        "file": {
          "anyOf": [
            {
              "description": "Path relative to the job's asset root. No absolute paths, no '..'.",
              "maxLength": 1024,
              "minLength": 1,
              "pattern": "^(?!/)(?!.*\\.\\.)[^\\x00]+$",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "'.ass' (burned as-is) or '.words.json' (list of segments).",
          "title": "File"
        },
        "style": {
          "$ref": "#/$defs/SubtitleStyle",
          "default": {
            "font_family": "Inter",
            "font_file": null,
            "font_size": 76,
            "bold": true,
            "italic": false,
            "uppercase": false,
            "letter_spacing": 0.0,
            "primary_color": "#FFFFFF",
            "highlight_color": "#FFD400",
            "outline_color": "#000000",
            "shadow_color": "#00000080",
            "outline": 6.0,
            "shadow": 0.0,
            "box": false,
            "alignment": 2,
            "margin_l": null,
            "margin_r": null,
            "margin_v": null,
            "max_chars_per_line": 18,
            "max_lines": 2,
            "pop_scale": 112
          }
        },
        "callout_style": {
          "anyOf": [
            {
              "$ref": "#/$defs/SubtitleStyle"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        },
        "segments": {
          "default": [],
          "items": {
            "$ref": "#/$defs/SubtitleSegment"
          },
          "maxItems": 2000,
          "title": "Segments",
          "type": "array"
        }
      },
      "title": "Subtitles",
      "type": "object"
    },
    "Transition": {
      "additionalProperties": false,
      "properties": {
        "from_scene": {
          "description": "Lowercase identifier, unique within its collection.",
          "pattern": "^[a-z0-9][a-z0-9_\\-]{0,63}$",
          "title": "From Scene",
          "type": "string"
        },
        "to_scene": {
          "description": "Lowercase identifier, unique within its collection.",
          "pattern": "^[a-z0-9][a-z0-9_\\-]{0,63}$",
          "title": "To Scene",
          "type": "string"
        },
        "type": {
          "default": "fade",
          "enum": [
            "cut",
            "fade",
            "fadeblack",
            "fadewhite",
            "fadegrays",
            "fadefast",
            "fadeslow",
            "dissolve",
            "wipeleft",
            "wiperight",
            "wipeup",
            "wipedown",
            "slideleft",
            "slideright",
            "slideup",
            "slidedown",
            "smoothleft",
            "smoothright",
            "smoothup",
            "smoothdown",
            "circleopen",
            "circleclose",
            "radial",
            "pixelize",
            "hblur",
            "zoomin",
            "squeezeh",
            "squeezev",
            "coverup",
            "coverdown",
            "revealup",
            "revealdown"
          ],
          "title": "Type",
          "type": "string"
        },
        "duration": {
          "default": 0.5,
          "maximum": 5,
          "minimum": 0,
          "title": "Duration",
          "type": "number"
        }
      },
      "required": [
        "from_scene",
        "to_scene"
      ],
      "title": "Transition",
      "type": "object"
    },
    "VideoScene": {
      "additionalProperties": false,
      "properties": {
        "id": {
          "description": "Lowercase identifier, unique within its collection.",
          "pattern": "^[a-z0-9][a-z0-9_\\-]{0,63}$",
          "title": "Id",
          "type": "string"
        },
        "duration": {
          "anyOf": [
            {
              "description": "Seconds, > 0.",
              "exclusiveMinimum": 0,
              "maximum": 600,
              "type": "number"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Exactly one of duration / duration_beats.",
          "title": "Duration"
        },
        "duration_beats": {
          "anyOf": [
            {
              "exclusiveMinimum": 0,
              "maximum": 512,
              "type": "number"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Duration Beats"
        },
        "fit": {
          "default": "cover",
          "enum": [
            "cover",
            "contain",
            "blur_pad"
          ],
          "title": "Fit",
          "type": "string"
        },
        "fx": {
          "anyOf": [
            {
              "$ref": "#/$defs/SceneFx"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        },
        "callouts": {
          "default": [],
          "items": {
            "$ref": "#/$defs/Callout"
          },
          "maxItems": 20,
          "title": "Callouts",
          "type": "array"
        },
        "type": {
          "const": "video",
          "title": "Type",
          "type": "string"
        },
        "src": {
          "description": "Path relative to the job's asset root. No absolute paths, no '..'.",
          "maxLength": 1024,
          "minLength": 1,
          "pattern": "^(?!/)(?!.*\\.\\.)[^\\x00]+$",
          "title": "Src",
          "type": "string"
        },
        "trim_in": {
          "default": 0.0,
          "description": "Seconds, >= 0.",
          "maximum": 3600,
          "minimum": 0,
          "title": "Trim In",
          "type": "number"
        },
        "speed": {
          "default": 1.0,
          "maximum": 4,
          "minimum": 0.25,
          "title": "Speed",
          "type": "number"
        },
        "loop_if_short": {
          "default": true,
          "description": "Loop the clip if it is shorter than the scene; else freeze last frame.",
          "title": "Loop If Short",
          "type": "boolean"
        }
      },
      "required": [
        "id",
        "type",
        "src"
      ],
      "title": "VideoScene",
      "type": "object"
    },
    "Vignette": {
      "additionalProperties": false,
      "properties": {
        "angle": {
          "default": 0.6283185,
          "description": "Radians; PI/5 default.",
          "exclusiveMinimum": 0,
          "maximum": 1.5707963,
          "title": "Angle",
          "type": "number"
        }
      },
      "title": "Vignette",
      "type": "object"
    },
    "Word": {
      "additionalProperties": false,
      "properties": {
        "text": {
          "maxLength": 64,
          "minLength": 1,
          "title": "Text",
          "type": "string"
        },
        "start": {
          "description": "Seconds, >= 0.",
          "maximum": 3600,
          "minimum": 0,
          "title": "Start",
          "type": "number"
        },
        "end": {
          "description": "Seconds, > 0.",
          "exclusiveMinimum": 0,
          "maximum": 600,
          "title": "End",
          "type": "number"
        }
      },
      "required": [
        "text",
        "start",
        "end"
      ],
      "title": "Word",
      "type": "object"
    }
  },
  "additionalProperties": false,
  "properties": {
    "schema_version": {
      "const": "1.0",
      "default": "1.0",
      "title": "Schema Version",
      "type": "string"
    },
    "project": {
      "$ref": "#/$defs/Project"
    },
    "canvas": {
      "$ref": "#/$defs/Canvas",
      "default": {
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "background_color": "#000000",
        "safe_zone": "composite",
        "pixel_format": "yuv420p"
      }
    },
    "beat_grid": {
      "anyOf": [
        {
          "$ref": "#/$defs/BeatGrid"
        },
        {
          "type": "null"
        }
      ],
      "default": null
    },
    "audio_tracks": {
      "default": [],
      "items": {
        "$ref": "#/$defs/AudioTrack"
      },
      "maxItems": 16,
      "title": "Audio Tracks",
      "type": "array"
    },
    "scenes": {
      "items": {
        "discriminator": {
          "mapping": {
            "color": "#/$defs/ColorScene",
            "image": "#/$defs/ImageScene",
            "video": "#/$defs/VideoScene"
          },
          "propertyName": "type"
        },
        "oneOf": [
          {
            "$ref": "#/$defs/ImageScene"
          },
          {
            "$ref": "#/$defs/VideoScene"
          },
          {
            "$ref": "#/$defs/ColorScene"
          }
        ]
      },
      "maxItems": 500,
      "minItems": 1,
      "title": "Scenes",
      "type": "array"
    },
    "transitions": {
      "default": [],
      "items": {
        "$ref": "#/$defs/Transition"
      },
      "maxItems": 499,
      "title": "Transitions",
      "type": "array"
    },
    "subtitles": {
      "anyOf": [
        {
          "$ref": "#/$defs/Subtitles"
        },
        {
          "type": "null"
        }
      ],
      "default": null
    },
    "export_preset": {
      "$ref": "#/$defs/ExportPreset",
      "default": {
        "name": "vertical_1080p",
        "container": "mp4",
        "video_codec": "libx264",
        "crf": 18,
        "preset": "medium",
        "profile": "high",
        "level": "4.2",
        "max_bitrate_kbps": null,
        "gop_seconds": 2.0,
        "audio_codec": "aac",
        "audio_bitrate_kbps": 192,
        "sample_rate": 48000,
        "loudness": {
          "integrated_lufs": -14.0,
          "lra": 11.0,
          "true_peak_dbtp": -1.5,
          "two_pass": true
        },
        "faststart": true
      }
    }
  },
  "required": [
    "project",
    "scenes"
  ],
  "title": "Timeline",
  "type": "object"
}
```
