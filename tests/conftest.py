import os
import shutil

import pytest

HAVE_RUNNER = os.name == "posix" and all(map(shutil.which, ("ffmpeg", "pgrep")))

# The runner kills FFmpeg through POSIX process groups. CI sets CLIPFORGE_REQUIRE_FFMPEG on Linux, so
# there these tests fail instead of being skipped if FFmpeg is missing.
needs_ffmpeg = pytest.mark.skipif(
    not HAVE_RUNNER and not os.environ.get("CLIPFORGE_REQUIRE_FFMPEG"),
    reason="needs ffmpeg and pgrep on a POSIX system",
)
