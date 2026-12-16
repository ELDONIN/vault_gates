"""Точка входа пакета: `python3 -m vault_gates` (корень drop-box — текущий каталог)."""

import sys

from .cli import script_main

if __name__ == "__main__":
    sys.exit(script_main())
