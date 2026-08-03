"""Capture the running workbench for the README.

Start ``dispute-lab ui`` first, then run this. Uses an installed Edge or Chrome,
so no browser download is needed.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

OUT = Path(__file__).resolve().parents[1] / "docs" / "images"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://localhost:8502")
    parser.add_argument("--channel", default="msedge", choices=["msedge", "chrome"])
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=args.channel, headless=True)
        try:
            page = browser.new_page(viewport={"width": 1360, "height": 1150})
            page.goto(args.url)
            page.get_by_role("button", name="Run investigation").wait_for(timeout=60_000)

            page.get_by_role("combobox").first.click()
            page.get_by_role("option", name="CASE-1012").click()
            expect(page.get_by_role("heading", name="CASE-1012")).to_be_visible(timeout=30_000)
            page.get_by_role("button", name="Run investigation").click()
            expect(page.get_by_text("last run: Reference workflow")).to_be_visible(timeout=30_000)
            page.get_by_role("tab", name="Run activity").click()
            expect(page.get_by_text("Proposals and simulated actions")).to_be_visible()
            page.wait_for_timeout(2_000)
            page.screenshot(path=OUT / "run-activity.png")

            page.get_by_role("tab", name="Evaluation lab").click()
            expect(page.get_by_text("fixed synthetic development cases")).to_be_visible()
            page.locator(".js-plotly-plot").first.wait_for(timeout=30_000)
            page.wait_for_timeout(2_000)
            page.screenshot(path=OUT / "evaluation-lab.png")

        finally:
            browser.close()
    print(f"Saved screenshots to {OUT}")


if __name__ == "__main__":
    main()
