"""Store a Tobi podcast bookmark in Home Assistant."""

import asyncio
from datetime import UTC, datetime
from hashlib import sha256
from hmac import compare_digest
import json
import math
import re

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import SupportsResponse
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.storage import Store

from .const import DOMAIN, PAIRING_CODE_HASH

MAX_BODY_BYTES = 16_384
EMPTY_STATE = {"revision": 0, "bookmark": None, "operation_id": None}


async def async_setup(hass, config):
    hass.http.register_view(BookmarkView(hass))
    return True


async def async_setup_entry(hass, entry):
    store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}", private=True, atomic_writes=True)
    state = await store.async_load()
    bookmark_store = BookmarkStore(store, state or EMPTY_STATE, entry.data[PAIRING_CODE_HASH])
    hass.data[DOMAIN] = bookmark_store

    async def get_bookmark(_call):
        return {key: bookmark_store.state[key] for key in ("revision", "bookmark")}

    async_register_admin_service(
        hass, DOMAIN, "get_bookmark", get_bookmark, supports_response=SupportsResponse.ONLY
    )
    return True


async def async_unload_entry(hass, entry):
    hass.services.async_remove(DOMAIN, "get_bookmark")
    store = hass.data.pop(DOMAIN, None)
    if store is not None:
        async with store.lock:
            store.active = False
    return True


async def async_remove_entry(hass, entry):
    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}").async_remove()


class BookmarkStore:
    def __init__(self, store, state, code_hash):
        self.store = store
        self.state = state
        self.code_hash = code_hash
        self.lock = asyncio.Lock()
        self.active = True

    async def write(self, bookmark, base_revision, operation_id):
        async with self.lock:
            if not self.active:
                raise web.HTTPForbidden()
            if self.state["operation_id"] == operation_id:
                return self.state, 200
            if self.state["revision"] != base_revision:
                return self.state, 409
            next_state = {
                "revision": base_revision + 1,
                "bookmark": bookmark,
                "operation_id": operation_id,
                "updated_at": datetime.now(UTC).isoformat(),
            }
            await self.store.async_save(next_state)
            if await self.store.async_load() != next_state:
                raise web.HTTPServiceUnavailable()
            self.state = next_state
            return self.state, 200


def validated_payload(payload):
    if not isinstance(payload, dict):
        raise ValueError
    bookmark = payload.get("bookmark")
    revision = payload.get("base_revision")
    operation_id = payload.get("operation_id")
    if type(revision) is not int or not 0 <= revision < 2**53:
        raise ValueError
    if not isinstance(operation_id, str) or not re.fullmatch(r"[0-9a-fA-F-]{36}", operation_id):
        raise ValueError
    if not isinstance(bookmark, dict):
        raise ValueError

    episode_id = bookmark.get("episode_id")
    title = bookmark.get("title")
    if not isinstance(episode_id, str) or not re.fullmatch(r"[0-9a-f]{64}", episode_id):
        raise ValueError
    if not isinstance(title, str) or not title.strip() or len(title) > 512:
        raise ValueError
    position = bookmark.get("position")
    if type(position) not in (int, float) or not 0 <= position <= 604800 or not math.isfinite(position):
        raise ValueError
    if type(bookmark.get("completed")) is not bool:
        raise ValueError
    return {
        "episode_id": episode_id,
        "title": title,
        "position": position,
        "completed": bookmark["completed"],
    }, revision, operation_id


class BookmarkView(HomeAssistantView):
    url = "/api/readtako_podcasts/v1/bookmark"
    name = "api:readtako_podcasts:bookmark"
    # The Tobi code authorizes this endpoint only. It is not a Home Assistant account token.
    requires_auth = False

    def __init__(self, hass):
        self.hass = hass

    def _authorized_store(self, request):
        authorization = request.headers.get("Authorization", "")
        if not re.fullmatch(r"Bearer [0-9a-f]{64}", authorization):
            raise web.HTTPForbidden()
        store = self.hass.data.get(DOMAIN)
        supplied_hash = sha256(authorization[7:].encode()).hexdigest()
        if store is None or not compare_digest(supplied_hash, store.code_hash):
            raise web.HTTPForbidden()
        return store

    async def get(self, request):
        store = self._authorized_store(request)
        return self.json(store.state, headers={"Cache-Control": "no-store"})

    async def post(self, request):
        store = self._authorized_store(request)
        size = request.content_length
        if size is None or size > MAX_BODY_BYTES:
            return self.json({"message": "Bookmark too large"}, status_code=413)
        try:
            async with asyncio.timeout(5):
                raw = await request.content.readexactly(size)
            payload = validated_payload(json.loads(raw))
        except (ValueError, UnicodeError, TimeoutError, asyncio.IncompleteReadError, RecursionError):
            return self.json({"message": "Invalid bookmark"}, status_code=400)

        if self.hass.data.get(DOMAIN) is not store:
            raise web.HTTPForbidden()
        state, status = await store.write(*payload)
        return self.json(state, status_code=status, headers={"Cache-Control": "no-store"})
