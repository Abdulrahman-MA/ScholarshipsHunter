import argparse
import os
import sys
from playwright.sync_api import sync_playwright

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import config


PORTALS = {
    "profellow": (
        "ProFellow",
        "https://www.profellow.com/sign-in",
        "profellow_session",
    ),
    "wemakescholars": (
        "WeMakeScholars",
        "https://www.wemakescholars.com/masters-scholarships-in-physics-to-study-abroad",
        "wemakescholars_session",
    ),
    "mastersportal": (
        "MastersPortal",
        "https://www.mastersportal.com/search/scholarships/master/physics",
        "mastersportal_session",
    ),
}


def launch_scrapers_session(portal: str = "all"):
    selected_keys = list(PORTALS.keys()) if portal == "all" else [portal]
    for key in selected_keys:
        if key not in PORTALS:
            raise ValueError(f"Unknown portal: {key}")

    print("\nOpening Scholarship Websites in their own persistent session directories...")
    print("Please sign in, accept cookies, or solve any verification prompts for each portal.")
    print("Close each browser window when finished to save its session and proceed.")

    from playwright_stealth import Stealth

    stealth_plugin = Stealth()

    with sync_playwright() as p:
        for idx, key in enumerate(selected_keys, start=1):
            display_name, url, session_folder = PORTALS[key]
            user_data_dir = os.path.join(config.DATA_DIR, session_folder)
            os.makedirs(user_data_dir, exist_ok=True)

            print(f"\n[{idx}/{len(selected_keys)}] {display_name}: {url}")
            print(f"  Session directory: {user_data_dir}")

            browser = p.chromium.launch_persistent_context(
                user_data_dir=user_data_dir,
                headless=False,
                viewport={"width": 1280, "height": 800},
                ignore_default_args=["--enable-automation"],
                args=["--disable-blink-features=AutomationControlled"],
            )
            try:
                page = browser.pages[0] if browser.pages else browser.new_page()
                stealth_plugin.apply_stealth_sync(page)
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=30000)
                except Exception:
                    print(
                        f"  (Note: {display_name} took a while to load; you can interact with it directly)"
                    )

                print(
                    f"  {display_name} opened! Close the browser window when done to save session data."
                )
                try:
                    browser.wait_for_event("close", timeout=0)
                except Exception:
                    pass
            finally:
                try:
                    browser.close()
                except Exception:
                    pass

            print(f"  {display_name} session saved to {user_data_dir}")

    print("\nScraper browser session(s) closed. Session data saved successfully!")


def run(argv=None):
    parser = argparse.ArgumentParser(description="Preload and log into protected scholarship portals")
    parser.add_argument("--auto", action="store_true", help="Launch portal tabs directly without prompt")
    parser.add_argument(
        "--portal",
        choices=["all", "profellow", "wemakescholars", "mastersportal"],
        default="all",
        help="Portal session to open (default: all sequentially)",
    )
    args = parser.parse_args(argv)

    print("==================================================")
    print(" AUTO-PRELOAD & MANUAL LOGIN UTILITY ")
    print(" Portals: ProFellow, WeMakeScholars, MastersPortal")
    print("==================================================")
    launch_scrapers_session(portal=args.portal)


if __name__ == "__main__":
    run()
