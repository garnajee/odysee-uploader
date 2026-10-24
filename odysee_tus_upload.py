#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Publie une vidéo MP4 sur Odysee (TUS + stream_create).

Ce point d'entrée reste volontairement mince : toute la logique est dans
``odysee_uploader``.

Exemple :
    python3 odysee_tus_upload.py video.mp4 --metadata video.upload.json
"""

from __future__ import annotations

import sys
from pathlib import Path

from odysee_uploader.cli_upload import main

if __name__ == "__main__":
    raise SystemExit(main(project_dir=Path(__file__).resolve().parent))
