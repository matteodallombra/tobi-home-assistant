"""Validate and persist the Tobi library and its ordered playable episodes."""

import asyncio
import re
from urllib.parse import urlsplit

from aiohttp import web

CATALOG_BODY_BYTES = 8 * 1024 * 1024
EMPTY_CATALOG = {"shows": [], "episodes": []}


def _string(item, key, maximum):
    value = item.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError
    return value


def validate_catalog(payload):
    if not isinstance(payload, dict):
        raise ValueError
    shows = payload.get("shows")
    episodes = payload.get("episodes")
    if not isinstance(shows, list) or not isinstance(episodes, list):
        raise ValueError
    if len(shows) > 2000 or len(episodes) > 20000:
        raise ValueError

    show_index = {}
    for show in shows:
        if not isinstance(show, dict):
            raise ValueError
        show_id = _string(show, "id", 64)
        if not re.fullmatch(r"[0-9a-f-]{36}", show_id) or show_id in show_index:
            raise ValueError
        show_index[show_id] = {"id": show_id, "title": _string(show, "title", 512)}

    episode_index = {}
    for episode in episodes:
        if not isinstance(episode, dict):
            raise ValueError
        episode_id = _string(episode, "id", 64)
        show_id = _string(episode, "show_id", 64)
        if not re.fullmatch(r"[0-9a-f]{64}", episode_id) or episode_id in episode_index:
            raise ValueError
        if show_id not in show_index:
            raise ValueError
        address = _string(episode, "audio_url", 8192)
        url = urlsplit(address)
        if url.scheme not in ("http", "https") or not url.hostname or url.username is not None:
            raise ValueError
        duration = episode.get("duration")
        published = episode.get("published")
        if type(duration) is not int or not 0 <= duration <= 604800:
            raise ValueError
        if type(published) is not int or not -62135596800 <= published <= 253402300799:
            raise ValueError
        episode_index[episode_id] = {
            "id": episode_id,
            "show_id": show_id,
            "title": _string(episode, "title", 512),
            "audio_url": address,
            "duration": duration,
            "published": published,
        }
    return {"shows": list(show_index.values()), "episodes": list(episode_index.values())}


class CatalogStore:
    def __init__(self, store, catalog):
        self.store = store
        self.catalog = catalog
        self.episodes = {episode["id"]: episode for episode in catalog["episodes"]}
        self.lock = asyncio.Lock()
        self.active = True

    async def write(self, catalog):
        async with self.lock:
            if not self.active:
                raise web.HTTPForbidden()
            if catalog == self.catalog:
                return
            await self.store.async_save(catalog)
            if await self.store.async_load() != catalog:
                raise web.HTTPServiceUnavailable()
            self.catalog = catalog
            self.episodes = {episode["id"]: episode for episode in catalog["episodes"]}
