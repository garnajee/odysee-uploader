"""Video preparation and publishing for Odysee.

The package is deliberately split into modules with a single responsibility:

- :mod:`odysee_uploader.config`: configuration discovery and merging;
- :mod:`odysee_uploader.metadata`: claim metadata construction;
- :mod:`odysee_uploader.media`: ffmpeg probing and conversion;
- :mod:`odysee_uploader.preparation`: preparation orchestration;
- :mod:`odysee_uploader.http` / :mod:`odysee_uploader.tus`: transport;
- :mod:`odysee_uploader.auth` / :mod:`odysee_uploader.channels`: account;
- :mod:`odysee_uploader.publishing`: Odysee claim publishing;
- :mod:`odysee_uploader.odysync`: historical OdyseeSync transport.
"""

from __future__ import annotations

__version__ = "2.1.0"
__all__ = ["__version__"]
