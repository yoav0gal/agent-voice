"""Keep the bundled eSpeak data reachable from deeply nested macOS installs."""

from __future__ import annotations

import os
import sys
import tempfile
from functools import cache
from pathlib import Path

# With the bundled macOS library, a 160-byte data path causes native exit(1)
# instead of a Python error, even though the files exist.
# Leave room for the child name when the wrapper passes a data directory
# instead of its parent to the native library.
_MAX_DATA_PATH = 150


@cache
def _short_parent(data: Path) -> tempfile.TemporaryDirectory:
    # The wrapper resolves its argument, so alias the child that eSpeak looks
    # up inside the parent. Keep the private directory for the runtime lifetime.
    root = tempfile.TemporaryDirectory(prefix="av-")
    try:
        alias = Path(root.name).resolve() / "espeak-ng-data"
        if len(os.fsencode(alias)) > _MAX_DATA_PATH:
            raise RuntimeError("Use a shorter temporary directory for eSpeak")
        alias.symlink_to(data, target_is_directory=True)
    except BaseException:
        root.cleanup()
        raise
    return root


def espeak_options() -> dict:
    if sys.platform != "darwin":
        return {}
    import espeakng_loader
    from kokoro_onnx.config import EspeakConfig

    data = Path(espeakng_loader.get_data_path()).resolve()
    if len(os.fsencode(data)) <= _MAX_DATA_PATH:
        return {}
    parent = _short_parent(data)
    return {"espeak_config": EspeakConfig(data_path=parent.name)}
