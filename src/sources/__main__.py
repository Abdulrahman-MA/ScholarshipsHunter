"""Module entrypoint for `python -m src.sources`."""

from __future__ import annotations

from src.sources.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
