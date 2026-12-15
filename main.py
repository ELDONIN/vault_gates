#!/usr/bin/env python3
"""Точка входа vault_gates."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vault_gates.cli import cli_main  # noqa: E402

if __name__ == "__main__":
    sys.exit(cli_main(ROOT, sys.argv[1:]))
