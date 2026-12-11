#!/usr/bin/env python3
"""
DocuVoice Reader — Accessible OCR + Text-to-Speech Document Reader
=====================================================================
Run with:

    python main.py

See README.md for setup instructions (Tesseract OCR + Poppler must be
installed separately as system packages — they are not pip-installable).
"""

import sys
import traceback


def main():
    try:
        from reader_app.gui import run_app
        run_app()
    except Exception:
        print("DocuVoice Reader failed to start:", file=sys.stderr)
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
