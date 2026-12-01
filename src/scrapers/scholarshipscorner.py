import argparse
import os
import sys

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from scrapers import portal_feeds


def run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scholarships Corner Portal Harvester")
    parser.add_argument("--pages", type=int, default=2, help="Number of archive pages to sweep (Default: 2)")
    parser.add_argument("--per-page", type=int, default=20, help="Number of posts per page (Max: 100, Default: 20)")
    parser.add_argument("--no-eval", action="store_true", help="Skip running backlog evaluation after scraping")
    args = parser.parse_args(argv)

    forwarded = [
        "--portal",
        "scholarshipscorner",
        "--pages",
        str(args.pages),
        "--per-page",
        str(args.per_page),
    ]
    if args.no_eval:
        forwarded.append("--no-eval")
    return portal_feeds.run(forwarded)


if __name__ == "__main__":
    raise SystemExit(run())
