"""Install the small client in a private fake home without contacting a host."""

from pathlib import Path
import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="macOS shell launcher")


def test_client_only_install(tmp_path):
    root = Path(__file__).resolve().parents[1]
    home = tmp_path / "test client"
    fake = tmp_path / "tools"
    fake.mkdir()
    home.mkdir()
    (fake / "python3").symlink_to(sys.executable)
    subprocess.run(
        [
            sys.executable,
            str(root / "tools/build_pilot_client.py"),
            str(fake / "client.pyz"),
        ],
        check=True,
    )
    ssh = fake / "ssh"
    ssh.write_text(
        """#!/bin/sh
case "$*" in
    *client.pyz*) cat "$FIXTURE/client.pyz" ;;
    *origin*) echo "https://test.example.ts.net:10010" ;;
    *token*) printf '%040d' 1 ;;
    *) exit 2 ;;
esac
"""
    )
    ssh.chmod(0o700)
    env = dict(HOME=str(home), PATH=f"{fake}:/usr/bin:/bin", FIXTURE=str(fake))
    cmd = [
        "/bin/sh",
        str(root / "tools/install_pilot_client.sh"),
        "--client-only",
        "test-mini",
    ]
    subprocess.run(cmd, env=env, capture_output=True, check=True)
    command = home / ".local/bin/agent-voice"
    profile = home / "Library/Application Support/Agent Voice Pilot"
    assert (profile / "token").stat().st_mode & 0o077 == 0
    assert not (profile / "cli-env").exists()
    assert subprocess.run(cmd, env=env, capture_output=True).returncode == 1

    # Replace only the fixture interpreter with an argument recorder. No network.
    spy = fake / "spy"
    spy.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\ncat\n")
    spy.chmod(0o700)
    (profile / "python").write_text(str(spy))
    answer = subprocess.check_output(
        [command, "speak", "--t3", "--label", "Test SR"],
        env=env,
        input="Hello שלום",
        text=True,
    )
    assert answer.splitlines()[-5:] == [
        "speak",
        "--t3-html",
        "--label",
        "Test SR",
        "Hello שלום",
    ]
    for args, updates in [
        (["speak", "private"], {}),
        (["speak", "--local"], {}),
        (["speak", "--t3"], {"AGENT_VOICE_REMOTE_URL": "https://other.example"}),
        (["speak", "--t3"], {"AGENT_VOICE_HOME": "/other"}),
    ]:
        rejected = subprocess.run(
            [command, *args], env=env | updates, capture_output=True
        )
        assert rejected.returncode == 2 and not rejected.stdout
