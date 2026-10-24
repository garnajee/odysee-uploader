"""Préparation et publication de vidéos sur Odysee.

Le paquet est volontairement découpé en modules à responsabilité unique :

- :mod:`odysee_uploader.config` : découverte et fusion de la configuration ;
- :mod:`odysee_uploader.metadata` : construction des métadonnées de claim ;
- :mod:`odysee_uploader.media` : interrogation et conversion ffmpeg ;
- :mod:`odysee_uploader.preparation` : orchestration de la préparation ;
- :mod:`odysee_uploader.http` / :mod:`odysee_uploader.tus` : transport ;
- :mod:`odysee_uploader.auth` / :mod:`odysee_uploader.channels` : compte ;
- :mod:`odysee_uploader.publishing` : publication d'un claim Odysee ;
- :mod:`odysee_uploader.odysync` : transport historique OdyseeSync.
"""

from __future__ import annotations

__version__ = "2.0.0"
__all__ = ["__version__"]
