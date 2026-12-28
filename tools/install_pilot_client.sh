#!/bin/sh
# Run on a MacBook with trusted SSH access to the mini. The installed
# command uses HTTPS only. Do not copy the token into the shell or a prompt.
set -eu
umask 077
base="$HOME/Library/Application Support/Agent Voice Pilot"
bin="$HOME/.local/bin"
command="$bin/agent-voice-pilot"
client_only=false
if [ "${1:-}" = --client-only ]; then
    shift
    client_only=true
    if command -v agent-voice >/dev/null 2>&1 || [ -e "$bin/agent-voice" ] || [ -L "$bin/agent-voice" ]; then
        echo "Existing Agent Voice command detected. Use the regular installation." >&2
        exit 1
    fi
fi
host=${1:?Pass the trusted SSH alias of the synthesis host}
if [ -e "$base" ] || [ -L "$base" ] || [ -e "$command" ] || [ -L "$command" ]; then
    echo "Existing pilot detected. Refusing to overwrite it." >&2
    exit 1
fi
python=$(command -v python3)
"$python" -I -S -c 'import sys; assert sys.version_info >= (3,9)'
mkdir -p "$bin" "$HOME/Library/Application Support"
stage=$(mktemp -d "$HOME/Library/Application Support/.voice-install.XXXXXXXX")
trap 'rm -rf "$stage"' EXIT
mkdir -m 700 "$stage/data"
# Each redirect goes directly to a private file with no credential in argv or stdout.
ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=6 "$host" 'cat "$HOME/Library/Application Support/Agent Voice Pilot/client.pyz"' > "$stage/client.pyz"
ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=6 "$host" 'cat "$HOME/Library/Application Support/Agent Voice Pilot/origin"' > "$stage/origin"
ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=6 "$host" 'cat "$HOME/Library/Application Support/Agent Voice Pilot/token"' > "$stage/token"
"$python" -I -S "$stage/client.pyz" --help >/dev/null
"$python" -I -S - "$stage" <<'PY'
from pathlib import Path
import re,sys
root=Path(sys.argv[1])
if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}",(root/"token").read_text().strip()):
    raise SystemExit("Invalid credential transfer")
origin = re.fullmatch(r"https://[a-zA-Z0-9.-]+\.ts\.net(?::([0-9]{1,5}))?", (root/"origin").read_text().strip())
if not origin or not 1 <= int(origin[1] or 443) <= 65535:
    raise SystemExit("Expected a private Tailscale HTTPS origin")
PY
printf '%s\n' "$python" > "$stage/python"
printf '%s\n' '{"voice":"toby","speed":1.5,"format":"mp3"}' > "$stage/data/config.json"
cat > "$stage/launcher" <<'LAUNCHER'
#!/bin/sh
set -eu
umask 077
base="$HOME/Library/Application Support/Agent Voice Pilot"
# The optional remote-only command accepts only explicit T3 submissions.
# Never redirect ordinary speak or --local text to the network.
if [ "${0##*/}" = agent-voice ]; then
    if [ "${1:-}" != speak ] || [ "${2:-}" != --t3 ] || [ "${AGENT_VOICE_HOME+x}" ] || [ "${AGENT_VOICE_REMOTE_URL+x}" ]; then
        echo "Remote-only client. Use agent-voice speak --t3 with the installed profile." >&2
        exit 2
    fi
    shift 2
    set -- speak --t3-html "$@"
fi
export AGENT_VOICE_HOME="$base/data"
AGENT_VOICE_REMOTE_URL=$(cat "$base/origin")
AGENT_VOICE_REMOTE_TOKEN=$(cat "$base/token")
export AGENT_VOICE_REMOTE_URL AGENT_VOICE_REMOTE_TOKEN
exec "$(cat "$base/python")" -I -S -X utf8 "$base/client.pyz" "$@"
LAUNCHER
chmod 700 "$stage/launcher"
mv "$stage" "$base"
trap - EXIT
ln -s "$base/launcher" "$command"
if [ "$client_only" = true ]; then
    ln -s "$base/launcher" "$bin/agent-voice"
fi
"$command" --help
