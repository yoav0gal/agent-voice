"""Offline, muted browser test for a synthetic T3 player from verify_remote.py.

Requires Playwright and its Chromium browser in a separate test environment.
Use only the generated local test fixture. No connection to the voice host
or system audio output is needed.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright


def verify(browser, fixture: Path, width: int):
    mobile = width < 500
    context = browser.new_context(
        viewport={"width": width, "height": 800},
        has_touch=mobile,
        is_mobile=mobile,
        offline=True,
    )
    try:
        page = context.new_page()
        page.set_default_timeout(8000)
        page.set_content(fixture.read_text(encoding="utf-8"))
        audio = page.locator("audio[controls]")
        logo = page.locator('svg[aria-label="Agent Voice"]')
        assert audio.count() == logo.count() == 1
        assert logo.is_visible() and logo.locator("path").count() >= 1
        assert page.locator("#fallback").is_hidden()
        box = audio.bounding_box()
        icon = logo.bounding_box()
        assert box and icon and icon["x"] + icon["width"] <= width
        assert box["x"] + box["width"] <= icon["x"]
        audio.evaluate("a => a.muted = true")
        page.wait_for_function(
            "Number.isFinite(document.querySelector('audio').duration)"
        )
        length = audio.evaluate("a => a.duration")
        assert length > 1 and audio.evaluate("a => a.paused")
        # Activate the native Chromium play control with one tap or click.
        engine = browser.browser_type.name

        def activate():
            if engine == "webkit":
                # Headless WebKit doesn't expose a working native play button.
                # This checks decoding and transport only, not a physical tap.
                audio.evaluate("a => a.play()")
            else:
                action = audio.tap if mobile else audio.click
                action(position={"x": 20, "y": box["height"] / 2})

        activate()
        page.wait_for_function("document.querySelector('audio').currentTime > 0.2")
        audio.evaluate("a => { a.pause(); a.currentTime = a.duration - 0.4 }")
        page.wait_for_function("!document.querySelector('audio').seeking")
        # Chromium refines its VBR duration estimate on seek. Compare
        # against the requested timestamp and separately require the end event.
        assert audio.evaluate("a => a.paused")
        assert abs(audio.evaluate("a => a.currentTime") - (length - 0.4)) < 0.1
        audio.evaluate("a => a.play()")
        page.wait_for_function("document.querySelector('audio').ended")
        activate()
        page.wait_for_function("""() => {
            const a = document.querySelector('audio')
            return !a.paused && a.currentTime > 0.1 && a.currentTime < 1
        }""")
        assert audio.evaluate("a => !a.error")
        print(
            json.dumps(
                {
                    "engine": engine,
                    "native_control": engine == "chromium",
                    "width": width,
                    "audio_seconds": length,
                    "replayed": True,
                }
            )
        )
    finally:
        context.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument(
        "--channel", help="use an installed Chromium channel such as chrome"
    )
    parser.add_argument("--webkit", action="store_true")
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = (
            playwright.webkit.launch()
            if args.webkit
            else playwright.chromium.launch(channel=args.channel, args=["--mute-audio"])
        )
        try:
            for width in (360, 390, 728):
                verify(browser, args.fixture.resolve(), width)
        finally:
            browser.close()
