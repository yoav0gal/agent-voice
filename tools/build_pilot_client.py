"""Build a small Python zipapp with no model runtime, credentials or user data."""

from pathlib import Path
import argparse
import zipfile


def build(output: Path):
    root = Path(__file__).resolve().parents[1] / "src"
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "__main__.py", "from agent_voice.pilot_client import main\nmain()\n"
        )
        for filename in (
            "__init__.py",
            "paths.py",
            "config.py",
            "remote.py",
            "t3.py",
            "pilot_catalog.py",
            "phonon_voices.json",
            "pilot_client.py",
            "templates/t3.html",
        ):
            relative = "agent_voice/" + filename
            archive.write(root / relative, relative)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    build(parser.parse_args().output)
