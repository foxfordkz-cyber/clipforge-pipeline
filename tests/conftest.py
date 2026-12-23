import os
import shutil

import pytest

REQUIRED = bool(os.environ.get("CLIPFORGE_REQUIRE_FFMPEG"))  # set in CI: a missing FFmpeg must fail, not skip

needs_ffmpeg = pytest.mark.skipif(
    not REQUIRED and not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg and ffprobe")
posix_only = pytest.mark.skipif(os.name != "posix", reason="needs a POSIX system")
