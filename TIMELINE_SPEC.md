# clipforge-pipeline: Timeline Specification v1.0

Status: implemented and tested, except the features listed at the start of section 5 · Target: FFmpeg 6.1 or newer with `--enable-libass` · Output: vertical 9:16, 1080x1920 (720x1280 preview), 30 or 60 fps, H.264/AAC MP4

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
7. What was verified, and how (7.1 by tests here · 7.2 while drafting, not reproducible)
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
| Paths | Relative to the job's asset root; absolute paths, `..`, `:`, backslashes and control characters are rejected. `:` would name an FFmpeg protocol (`file:`, `http:`, `concat:`) or a Windows drive. The check does not look at symbolic links, so the renderer must also resolve the path and confirm that it is still under the root. |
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
| `loop` | bool | false | `-stream_loop -1` on the input; with `trim_in`, `aloop` after the trim, so the skipped part stays out |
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
7. Audio fades fit inside the clip, if the track sets `duration`. Without it the clip length is known only after probing the file, so the renderer checks it.
8. Subtitle segments are sorted and non-overlapping; words are sorted, non-overlapping and inside their segment; no segment ends after the timeline.
9. Callouts start and end inside their scene, and end after they start.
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

This section describes [`compiler.py`](src/clipforge/compiler.py) (filter graph and arguments), [`captions.py`](src/clipforge/captions.py) (5.5) and [`render.py`](src/clipforge/render.py) (asset checks and the two FFmpeg runs). Stream labels in the formulas are chosen for reading; the compiler numbers them. Where the text says "measured", "seen in testing" or "the render", it refers to the drafting runs in section 7.2, which were made with an earlier compiler.

Not implemented: `subtitles.source: "file"`, `font_file`, `libx265`, `mov`, `beat_grid.offset` other than 0, and transparent scene or background colours. Looping a clip that also has `trim_in` is not implemented either, because `-stream_loop` goes back to the start of the file and would show the skipped part. A timeline that uses one of them is refused before FFmpeg starts, with an error that names the feature.

**Text and file names.** No text from a timeline enters the filter graph. Captions and callouts go into `subs.ass`, and each asset path is one item of the argument list. Two more rules follow from FFmpeg reading some inputs as instructions: images are opened with `-f image2 -pattern_type none`, so `%03d` in a file name is not a sequence, and `-format_whitelist` allows only plain media files, so a playlist renamed to `.mp4` cannot open other files. An asset that is a symbolic link out of the asset root is refused. `-map_metadata -1` keeps tags of the sources, such as a location, out of the result.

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
        linear=true,aresample=48000,atrim=end=T[aout]
```

* `linear=true` is a request: if the constant gain needed would push true peak over `TP`, `loudnorm` falls back to dynamic. With `print_format=json`, pass 2 would report this as `"normalization_type"`; the renderer does not log it yet.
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
* **Escaping** user text: `{` and `}` open override blocks, and `\` followed by `n`, `N` or `h` is a line break or hard space. The compiler writes `\{` and `\}`, which libass draws as plain braces, and inserts U+2060 (word joiner) after every `\`, so `C:\new\path` renders literally. Control characters, including line breaks, become one space. `tests/test_render.py` renders such text and measures its width.
* `uppercase` uses Python's Unicode-aware `str.upper()` (`ё → Ё`, `ә → Ә`, `ß → SS`).

#### 5.5.5 Burning: the `ass` filter

```
[x3]ass=filename=subs.ass,format=yuv420p[vout]
```

* `ass` (libass) options in 6.1/7.1: `filename|f`, `original_size`, `fontsdir`, `alpha`, `shaping` (auto | simple | complex). Prefer `ass` over `subtitles` for `.ass` input: it skips the subtitle decoder and honours every ASS feature.
* `shaping=complex` (HarfBuzz) is what `auto` picks when libass was built with HarfBuzz. It is needed for Arabic and Indic scripts and is harmless for Latin and Cyrillic.
* **Two levels of escaping** apply to option values inside `-filter_complex`. First escape the value (`\` → `\\`, `'` → `'\\\''`, `:` → `\:`), then quote it with `'…'` at graph level. The compiler avoids both: FFmpeg runs inside the job's work directory and the filter names the file without a path. This also avoids the `:` in Windows paths.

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

Rules for the renderer (rule 1 is implemented; the others wait for the Docker image and `font_file`):
1. Before rendering, look up every font family that the timeline uses in the output of `fc-list : family`. A missing family is a warning ("font 'Inter' is not installed, another one is used"), because the video is still usable. On Windows there is no `fc-list`, so the warning says that the fonts were not checked.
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
[0:v]scale=4320:7680:force_original_aspect_ratio=increase:flags=lanczos,crop=4320:7680,setsar=1,zoompan=z='1+(0.1)*(1-pow(1-(on/95),2))':x='max(0,min(iw-iw/zoom,(0.5+(0)*(1-pow(1-(on/95),2)))*iw-iw/zoom/2))':y='max(0,min(ih-ih/zoom,(0.5+(0)*(1-pow(1-(on/95),2)))*ih-ih/zoom/2))':d=97:s=1080x1920:fps=30,setsar=1,eq=brightness=0:contrast=1.04:saturation=1.05:gamma=1,fps=30,trim=end_frame=96,settb=AVTB,setpts=PTS-STARTPTS,scale=out_color_matrix=bt709:out_range=tv,format=yuv420p[s0];
[1:v]scale=4320:7680:force_original_aspect_ratio=increase:flags=lanczos,crop=4320:7680,setsar=1,zoompan=z='1.08+(0)*(on/239)':x='max(0,min(iw-iw/zoom,(0.38+(0.24)*(on/239))*iw-iw/zoom/2))':y='max(0,min(ih-ih/zoom,(0.5+(0)*(on/239))*ih-ih/zoom/2))':d=241:s=1080x1920:fps=30,setsar=1,eq=brightness=0:contrast=1.04:saturation=1.05:gamma=1,fps=30,trim=end_frame=240,settb=AVTB,setpts=PTS-STARTPTS,scale=out_color_matrix=bt709:out_range=tv,format=yuv420p[s1];
… [s2], [s3] same form …
color=c=0x101828:s=1080x1920:r=30:d=4.033333,fps=30,trim=end_frame=120,settb=AVTB,setpts=PTS-STARTPTS,scale=out_color_matrix=bt709:out_range=tv,format=yuv420p[s4];
[s0][s1]xfade=transition=slideleft:duration=0.4:offset=2.8[x0];
[x0][s2]xfade=transition=slideleft:duration=0.4:offset=10.4[x1];
[x1][s3]xfade=transition=slideleft:duration=0.4:offset=18[x2];
[x2][s4]xfade=transition=fade:duration=0.4:offset=25.6[x3];
[x3]ass=filename=subs.ass,format=yuv420p[vout];
[4:a]atrim=start=0:duration=29.6,asetpts=PTS-STARTPTS,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,volume=0dB,apad=whole_dur=29.6,atrim=end=29.6,asplit=2[a0][a0key1];
[5:a]atrim=start=0:duration=29.6,asetpts=PTS-STARTPTS,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,volume=-8dB,afade=t=in:st=0:d=0.5,afade=t=out:st=27.6:d=2,apad=whole_dur=29.6,atrim=end=29.6[a1];
[a1][a0key1]sidechaincompress=threshold=0.031623:ratio=8:attack=20:release=400:makeup=1:knee=2.82843:detection=rms:link=average[a1duck];
[a0][a1duck]amix=inputs=2:duration=longest:normalize=0[mix];
[mix]loudnorm=I=-14:TP=-1.5:LRA=11:measured_I=-19.59:measured_TP=-10:measured_LRA=1:measured_thresh=-29.59:offset=0.09:linear=true,aresample=48000,atrim=end=29.6[aout]
```

Inputs: `-i 00_hook.png -i 01_point_ratio.png -i 02_point_fps.png -i 03_point_loudness.png -i voiceover.wav -stream_loop -1 -i light_bed.wav`. The `measured_*` values are pass 1's output for that render.

## 7. What was verified, and how

### 7.1 By tests in this repository

`tests/test_timeline.py`, run by CI, checks that:

* the published JSON Schema is valid Draft 2020-12 and is exactly what the models generate;
* all five templates pass both the schema and the models, and have the length in the table below and 642, 888, 1314, 936 and 1200 frames, in the order of the table;
* the `xfade` offsets of `educational_explainer` are those worked out in 5.3, and the scene starts of `travel_cinematic_broll` fall on beats 0, 4, 8, 10, 12, 16, 24, 32, 34, 36, 40 and 44;
* timelines that break the rules in section 3 are rejected with a message about the broken rule.

`tests/test_compiler.py` and `tests/test_captions.py` check the filter graph, the arguments and the subtitle file without FFmpeg, including the example in section 6 and the ASS lines shown in 5.5.

`tests/test_render.py` renders short timelines in CI with FFmpeg 6.1 and 8.0 on Linux and the current Chocolatey build on Windows. It checks size, frame rate, exact frame count and the audio stream with ffprobe, and compares the colours of decoded frames for scenes, fit modes, pan, trim, speed, loop, transitions, effects, captions, highlight colours and special characters (the last on Linux only). It also measures loudness and ducking.

`tests/test_templates_render.py` renders the five templates at 1080x1920 with generated media and checks length, exact frame count, loudness within 1 LU of the target, and that no scene is empty. CI uploads one frame per second of each as `template-frames`.

### 7.2 While drafting (not reproducible from this repository)

The rest of this section records runs made while the specification was written, with a draft compiler and synthetic assets that were not kept. Treat these figures as notes that guided the design, not as results: they have to be measured again with the compiler in this repository.

Environment: FFmpeg **6.1.1** (Ubuntu build with libass, libfreetype, libfontconfig, libfribidi, libharfbuzz), Python 3.13, Pydantic 2.13.5, jsonschema 4.26 (Draft 2020-12), 4 vCPU / 15 GB RAM, no GPU. Assets were synthetic: `testsrc2` images and clips at the aspect ratios each template needs, band-limited gated noise as a speech stand-in (2.6 s on, 1.4 s off), synthesised tones as music.

**Renders.** Each template was compiled by the draft implementation of section 5 and rendered end to end with FFmpeg 6.1.1, two-pass loudness included. All five exited with code 0, produced 1080x1920 H.264 High with bt709 tags, and their container duration equals the computed `T` exactly.

| Template | fps / level | T (s) | Integrated | True peak | Total bitrate | Render time (4 vCPU) |
|---|---|---|---|---|---|---|
| `stress_test_edge_cases` | 60 / 4.2 | 10.700 | -13.8 LUFS | -6.1 dBTP | 3.07 Mb/s | ≈ 49 s |
| `educational_explainer` | 30 / 4.1 | 29.600 | -14.0 LUFS | -4.3 dBTP | 3.02 Mb/s | 63.5 s |
| `tech_repo_demo` | 60 / 4.2 | 21.900 | -14.0 LUFS | -2.5 dBTP | 3.43 Mb/s | 60.8 s |
| `travel_cinematic_broll` | 30 / 4.1 | 31.200 | -13.8 LUFS | -3.3 dBTP | 4.33 Mb/s | 33.2 s |
| `dark_folklore_story` | 30 / 4.1 | 40.000 | -14.0 LUFS | -3.8 dBTP | 16.46 Mb/s (capped; 42.9 uncapped) | 153.4 s |

Bitrates and loudness in the table are from the final renders, after the frame fix below. Loudness was measured on the output files with `ebur128=peak=true`. Where pass 2 kept `linear` normalisation, the result sits within 0.2 LU of the target; the stress test's pass-1 and pass-2 input measurements differed by 0.19 LU (-16.01 vs -15.82), which is why it lands at -13.8 rather than -14.0.

**Frame counts.** The benchmark's frame check (BENCHMARK_PLAN §8) found that timelines ending on an image scene came out one frame short (`dark_folklore_story` 1199 of 1200 frames, `stress_test_edge_cases` 641 of 642), because the `fps` filter drops `zoompan`'s last frame. After the `d = D + 1` fix in 5.2, every template re-rendered with exactly `round(T × fps)` frames: 642, 888, 1314, 936 and 1200 for the stress test, explainer, tech demo, travel and folklore templates, with loudness and bitrate unchanged.

**Visual checks** (frame strips extracted at scene midpoints and at transition midpoints): karaoke fill and sweep colours, `active_word` yellow, `word_pop` scaling, Cyrillic and Kazakh glyphs (Ә Ғ Қ Ң Ө Ұ Ү Һ І), literal `{json}` and `C:\new\path`, `blur_pad` backgrounds, `contain` bars, vignette, grade and grain, the travel dissolve, and the lowest caption pixel at about y 1248 (`composite`) and y 1260 (`tiktok`). Two defects found this way were fixed in the draft compiler: a 26-character hyphenated token ran off-screen (now split, 5.5.4), and non-monospace callouts were stuck at the callout style's size (now `Callout.font_size`).

**Missing optional audio.** The stress template's voiceover file does not exist and has `required: false`; the render logged the warning and substituted `anullsrc`, and the music ducking chain still linked.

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

The models are in [`src/clipforge/timeline/models.py`](src/clipforge/timeline/models.py). They need `pydantic>=2.10`. `regex_engine="python-re"` is needed because the asset-path pattern uses a look-ahead, which the default Rust regex engine rejects.

## 9. Appendix B: JSON Schema (generated)

The schema is in [`schema/timeline-1.0.schema.json`](schema/timeline-1.0.schema.json). Do not edit it by hand: run `clipforge schema schema/timeline-1.0.schema.json` after changing the models. A test fails if the file and the models differ. Reference it from templates with `"$schema"` only in editor configs (the root model forbids extra keys).
