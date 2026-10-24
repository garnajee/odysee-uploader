#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Publish an MP4 video to Odysee (TUS + stream_create).

This entry point is intentionally thin: all logic lives in
``odysee_uploader``.

Example:
    python3 odysee_upload.py video.mp4 --metadata video.upload.json
"""

from __future__ import annotations

import sys
from pathlib import Path

from odysee_uploader.cli_upload import main

if __name__ == "__main__":
    raise SystemExit(main(project_dir=Path(__file__).resolve().parent))
