"""Module entrypoint for `python -m src.ai`."""

from __future__ import annotations

from src.ai.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
