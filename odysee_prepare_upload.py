#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Prepare a video for Odysee (MP4 conversion + JSON metadata).

This entry point is intentionally thin: all logic lives in
``odysee_uploader``.

Example:
    python3 odysee_prepare_upload.py video.mkv --config config.toml
"""

from __future__ import annotations

import sys
from pathlib import Path

from odysee_uploader.cli_prepare import main

if __name__ == "__main__":
    raise SystemExit(main(project_dir=Path(__file__).resolve().parent))
