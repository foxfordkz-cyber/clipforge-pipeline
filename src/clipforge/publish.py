"""Give a finished file its final name."""
from __future__ import annotations

import contextlib
import os
import shutil


def publish(produced: str | os.PathLike, final: str | os.PathLike, owner: str) -> None:
    """Nobody ever sees half a file under the final name, and a failure leaves an older file there as it was.

    `owner` makes the name of the partial file unique, so that two publishers cannot write into the same one.
    """
    partial = f"{os.fspath(final)}.partial-{owner}"
    try:
        shutil.move(produced, partial)  # a copy if `produced` is on another disk
        os.replace(partial, final)
    finally:
        with contextlib.suppress(OSError):  # it is gone after a success; half a copy would keep a full disk full
            os.remove(partial)
