import argparse
import os
import sys
from playwright.sync_api import sync_playwright

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import config


def launch_scrapers_session():
    print("\nOpening Scholarship Websites (ProFellow, WeMakeScholars, MastersPortal) in tabs...")
    print("Please sign in, accept cookies, or solve any verification prompts on each tab.")
    print("Close the entire browser window when you are finished.")

    user_data_dir = os.path.join(config.DATA_DIR, "profellow_session")
    os.makedirs(user_data_dir, exist_ok=True)

    urls = [
        "https://www.profellow.com/sign-in",
        "https://www.wemakescholars.com/masters-scholarships-in-physics-to-study-abroad",
        "https://www.mastersportal.com/search/scholarships/master/physics",
    ]

    with sync_playwright() as p:
        browser = p.chromium.launch_persistent_context(
            user_data_dir=user_data_dir,
            headless=False,
            viewport={"width": 1280, "height": 800},
            ignore_default_args=["--enable-automation"],
            args=["--disable-blink-features=AutomationControlled"],
        )

        from playwright_stealth import Stealth

        stealth_plugin = Stealth()

        pages = []
        for i, url in enumerate(urls):
            page = browser.pages[0] if (i == 0 and browser.pages) else browser.new_page()
            stealth_plugin.apply_stealth_sync(page)
            print(f"  -> Preloading tab {i + 1}: {url}")
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
            except Exception:
                print(f"     (Note: Tab {i + 1} took a while to load, you can interact with it directly)")
            pages.append(page)

        print("\nAll tabs opened! Take your time logging in. Close the browser window when done.")
        try:
            browser.wait_for_event("close", timeout=0)
        except Exception:
            pass

    print("Scraper browser closed. Session data saved successfully!")


def run(argv=None):
    parser = argparse.ArgumentParser(description="Preload and log into protected scholarship portals")
    parser.add_argument("--auto", action="store_true", help="Launch portal tabs directly without prompt")
    parser.parse_args(argv)

    print("==================================================")
    print(" AUTO-PRELOAD & MANUAL LOGIN UTILITY ")
    print(" Portals: ProFellow, WeMakeScholars, MastersPortal")
    print("==================================================")
    launch_scrapers_session()


if __name__ == "__main__":
    run()
