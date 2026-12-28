import sys
from pathlib import Path

import pytest

from agent_voice.pronunciation import _short_parent, espeak_options


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS eSpeak path limit")
@pytest.mark.parametrize("length", [160, 166])
def test_long_data_path_uses_private_alias(tmp_path, monkeypatch, length):
    import espeakng_loader

    data = tmp_path / ("a" * max(1, length - len(bytes(tmp_path.resolve())) - 1))
    data.mkdir()
    monkeypatch.setattr(espeakng_loader, "get_data_path", lambda: str(data))
    try:
        config = espeak_options()["espeak_config"]
        link = Path(config.data_path) / "espeak-ng-data"
        assert link.is_symlink() and link.resolve() == data
        assert espeak_options()["espeak_config"].data_path == config.data_path
    finally:
        _short_parent.cache_clear()
