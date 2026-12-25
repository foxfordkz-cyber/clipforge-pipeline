"""Make small media files and look at rendered ones."""
import json
import re
import subprocess
from pathlib import Path


def ffmpeg(*args, cwd: Path | None = None) -> str:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-y", *map(str, args)],
                       capture_output=True, encoding="utf-8", errors="replace", cwd=cwd)
    assert r.returncode == 0, r.stderr[-3000:]
    return r.stderr


def picture(path: Path, color: str, size: str = "360x640") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg("-f", "lavfi", "-i", f"color=c={color}:s={size},format=rgb24", "-frames:v", "1",
           "-f", "image2", "-pattern_type", "none", "-update", "1", path)
    return path


def clip(path: Path, color: str, seconds: float = 1, size: str = "640x360", extra: tuple = ()) -> Path:
    ffmpeg("-f", "lavfi", "-i", f"color=c={color}:s={size}:r=25:d={seconds},format=rgb24",
           "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p", "-colorspace", "bt709",
           "-color_primaries", "bt709", "-color_trc", "bt709", "-c:v", "libx264", "-preset", "ultrafast", *extra, path)
    return path


def sound(path: Path, expression: str, seconds: float) -> Path:
    ffmpeg("-f", "lavfi", "-i", f"aevalsrc='{expression}':s=48000:d={seconds}", path)
    return path


def probe(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-show_streams", "-show_format", "-of", "json",
                          str(path)], capture_output=True, encoding="utf-8", check=True).stdout
    info = json.loads(out)
    return {s["codec_type"]: s for s in info["streams"]} | {"format": info["format"]}


def frame_times(path: Path) -> list[float]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "packet=pts_time", "-of", "json",
                          str(path)], capture_output=True, encoding="utf-8", check=True).stdout
    return sorted(float(p["pts_time"]) for p in json.loads(out)["packets"])


def frame_ssim(a: Path, b: Path) -> list[float]:
    """How alike two videos are, one value per frame. 1 means identical."""
    ffmpeg("-i", a, "-i", b, "-lavfi", "[0:v][1:v]ssim=stats_file=ssim.log", "-an", "-f", "null", "-", cwd=a.parent)
    return [float(x) for x in re.findall(r"All:([\d.]+)", (a.parent / "ssim.log").read_text())]


class Frame:
    """One decoded frame as RGB bytes."""

    def __init__(self, path: Path, seconds: float):
        v = probe(path)["video"]
        self.width, self.height = v["width"], v["height"]
        self.data = subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", "-ss", str(seconds), "-i", str(path), "-frames:v", "1",
             "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
        assert len(self.data) == self.width * self.height * 3, f"no frame at {seconds} s"

    def at(self, x: float, y: float) -> tuple[int, ...]:
        """The pixel at a position given as fractions of the width and height."""
        i = (int(y * (self.height - 1)) * self.width + int(x * (self.width - 1))) * 3
        return tuple(self.data[i:i + 3])

    def box(self, wanted) -> tuple[int, int, int, int] | None:
        """left, top, right, bottom of the pixels for which wanted(r, g, b) is true."""
        xs, ys = [], []
        for y in range(self.height):
            row = self.data[y * self.width * 3:(y + 1) * self.width * 3]
            if max(row) < 100:  # nothing drawn in this row; the tests use a black background
                continue
            hits = [x for x in range(self.width) if wanted(*row[3 * x:3 * x + 3])]
            if hits:
                xs += (hits[0], hits[-1])
                ys.append(y)
        return (min(xs), ys[0], max(xs), ys[-1]) if ys else None

    def contrast(self) -> int:
        return max(self.data) - min(self.data)


def near(a: tuple, b: tuple, tolerance: int = 8) -> bool:
    return all(abs(x - y) <= tolerance for x, y in zip(a, b))


def loudness(path: Path) -> float:
    report = ffmpeg("-i", path, "-map", "0:a", "-af", "ebur128", "-f", "null", "-")
    return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", report)[-1])


def level(path: Path, hertz: int, start: float, seconds: float) -> float:
    """Mean volume in dB of a narrow band around one frequency."""
    report = ffmpeg("-ss", start, "-t", seconds, "-i", path, "-map", "0:a",
                    "-af", f"bandpass=f={hertz}:width_type=h:w=40,volumedetect", "-f", "null", "-")
    return float(re.search(r"mean_volume: (-?[\d.]+) dB", report)[1])
