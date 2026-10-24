#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Prépare une vidéo pour Odysee (conversion MP4 + métadonnées JSON).

Ce point d'entrée reste volontairement mince : toute la logique est dans
``odysee_uploader``.

Exemple :
    python3 odysee_prepare_upload.py video.mkv --config config.toml
"""

from __future__ import annotations

import sys
from pathlib import Path

from odysee_uploader.cli_prepare import main

if __name__ == "__main__":
    raise SystemExit(main(project_dir=Path(__file__).resolve().parent))
