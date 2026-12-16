#!/usr/bin/env python3
"""Точка входа vault_gates (drop-box корень — каталог этого файла)."""

import sys
from pathlib import Path

from vault_gates.cli import cli_main

ROOT = Path(__file__).resolve().parent

if __name__ == "__main__":
    sys.exit(cli_main(ROOT, sys.argv[1:]))
