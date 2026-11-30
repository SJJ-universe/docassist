"""PyInstaller entry script for DocAssist.exe (same as `python -m docassist`)."""

import sys

from docassist.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
