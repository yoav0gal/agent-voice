"""Model-free client. All synthesis and script detection happen on the gateway."""

from __future__ import annotations

import argparse
import json
import sys

from .config import load_defaults


def add_commands(commands):
    from .pilot_catalog import ENGINE, VOICES

    embed = commands.add_parser(
        "embed", help="copy an existing MP3 into T3, waiting for completion if needed"
    )
    embed.add_argument("id")
    embed.add_argument("--label", default="Agent Voice")
    audio = commands.add_parser("audio", help="recover an MP3 from a cached T3 player")
    audio.add_argument("page")
    cancel = commands.add_parser("cancel")
    cancel.add_argument("id")
    speak = commands.add_parser("speak", help="submit a private recording")
    speak.add_argument("text", nargs="?", help="omit to read from stdin")
    speak.add_argument("--engine", choices=VOICES)
    speak.add_argument("-v", "--voice", choices=ENGINE)
    speak.add_argument("--format", choices=("mp3",))
    speak.add_argument(
        "--lang",
        type=str.lower,
        choices=("auto", "he", "he-il", "en", "en-us"),
        default="auto",
    )
    speak.add_argument("--label")
    speak.add_argument("--speed", type=float)
    mode = speak.add_mutually_exclusive_group()
    mode.add_argument(
        "--t3", action="store_true", help="stream from the private HTTPS origin"
    )
    mode.add_argument(
        "--t3-html",
        action="store_true",
        help="embed audio without a second MP3 file",
    )
    mode.add_argument(
        "--t3-inline",
        action="store_true",
        help="copy audio into the conversation, falling back to a private stream",
    )


def run(args):
    from .remote import request_remote

    if args.cmd == "audio":
        from .t3 import cached_audio

        print(json.dumps({"t3_audio_path": str(cached_audio(args.page))}))
    elif args.cmd == "embed":
        from .t3 import embed_recording

        print(json.dumps(embed_recording(args.id, args.label)))
    elif args.cmd == "cancel":
        print(json.dumps(request_remote({}, cancel=args.id)))
    else:
        from .pilot_catalog import ENGINE, select_voice
        from .remote import _speech_ready_text, validate_recipe
        from .t3 import attach_receipt

        defaults = load_defaults()
        voice = args.voice
        if not args.engine and not voice:
            voice = defaults.voice
            if voice not in ENGINE:
                print(
                    "Using af_heart because the configured voice is unavailable in the pilot",
                    file=sys.stderr,
                )
                voice = "af_heart"
        voice = select_voice(args.engine, voice)
        text = _speech_ready_text(
            args.text if args.text is not None else sys.stdin.read()
        )
        recipe = validate_recipe(
            dict(
                input=text,
                voice=voice,
                lang=args.lang,
                speed=defaults.speed if args.speed is None else args.speed,
                response_format="mp3"
                if args.t3_html or args.t3_inline or args.format == "mp3"
                else defaults.format,
                label=args.label or "Agent Voice",
            )
        )
        receipt = request_remote(recipe)
        if args.t3 or args.t3_inline or args.t3_html:
            receipt["t3_client"] = "agent-voice-pilot"
            attach_receipt(
                receipt,
                recipe["label"],
                inline=args.t3_inline or args.t3_html,
                native_audio=args.t3_inline,
            )
        print(json.dumps(receipt))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="agent-voice-pilot")
    add_commands(parser.add_subparsers(dest="cmd", required=True))
    args = parser.parse_args(argv)
    try:
        run(args)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc) or "Invalid recording parameters")


def configured_t3_client():
    """Opt-in only for the installed Mac profile, never a project or test home."""
    import os
    from pathlib import Path

    if sys.platform != "darwin" or "AGENT_VOICE_HOME" in os.environ:
        return None
    profile = Path.home() / "Library/Application Support/Agent Voice Pilot"
    return profile if (profile / "enable-t3").is_file() else None


def speak_on_pilot(args, text, profile):
    """Route the normal speak --t3 command through the same lightweight client."""
    import os
    import subprocess

    if (
        args.output
        or args.output_dir
        or args.play_after is not None
        or args.no_service
        or args.wait
        or args.controls
        or args.service_url is not None
        or args.model_id is not None
        or args.variant
        or args.legacy_model_variant
        or args.format not in (None, "mp3")
    ):
        raise ValueError("Use --local for local files, playback or model overrides.")
    # Pass only supported flags. The launcher's process owns the credential
    # and the pilot defaults. No mutation of the regular CLI's environment.
    launcher = profile / "launcher"
    command = [str(launcher), "speak", "--t3-html"]
    for name in ("voice", "speed", "lang", "label"):
        value = getattr(args, name)
        if value is not None:
            command.append(f"--{name}={value}")
    if not os.access(launcher, os.X_OK):
        raise RuntimeError("Private T3 client missing. Use --local for this machine.")
    try:
        result = subprocess.run(command, input=text.encode("utf-8"), timeout=6)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(
            "Private T3 request timed out. Acceptance unknown."
        ) from error
    except OSError as error:
        raise RuntimeError("Could not run the private T3 client") from error
    if result.returncode:
        raise SystemExit(result.returncode)
