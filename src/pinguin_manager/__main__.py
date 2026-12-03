"""Entry point for `python3 -m pinguin_manager` and CLI binary."""

from __future__ import annotations

import sys

from .ui.app import run_app


def main() -> int:
    """Start PinguinManager."""
    return run_app(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
