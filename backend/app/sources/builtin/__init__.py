"""Built-in adapters.

Only two ship with MangaFlow:

* :mod:`~app.sources.builtin.mangadex` - the official, public MangaDex API;
* :mod:`~app.sources.builtin.local_folder` - your own files on your own disk.

Everything else must be supplied by the user as a plugin (see
``app/sources/plugins/README.md``).
"""

from __future__ import annotations

__all__: list[str] = []
