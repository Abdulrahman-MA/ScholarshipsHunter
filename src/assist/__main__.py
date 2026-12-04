"""Module entrypoint for ``python -m src.assist``."""

from __future__ import annotations

from src.assist.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
