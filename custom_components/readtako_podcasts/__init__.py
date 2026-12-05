"""Store a Tobi podcast bookmark in Home Assistant."""

import asyncio
from datetime import UTC, datetime
from hashlib import sha256
from hmac import compare_digest
import json
import math
import re

from aiohttp import web
import probatio
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import SupportsResponse
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.storage import Store

from .catalog import CATALOG_BODY_BYTES, EMPTY_CATALOG, CatalogStore, validate_catalog
from .const import DOMAIN, PAIRING_CODE_HASH
from .speaker import SpeakerPlayback

MAX_BODY_BYTES = 16_384
EMPTY_STATE = {"revision": 0, "bookmark": None, "operation_id": None}


async def async_setup(hass, config):
    hass.http.register_view(BookmarkView(hass))
    hass.http.register_view(CatalogView(hass))
    return True


async def async_setup_entry(hass, entry):
    store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}", private=True, atomic_writes=True)
    state = await store.async_load()
    catalog_store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.catalog", private=True, atomic_writes=True)
    catalog = CatalogStore(catalog_store, await catalog_store.async_load() or EMPTY_CATALOG)
    bookmark_store = BookmarkStore(store, state or EMPTY_STATE, entry.data[PAIRING_CODE_HASH], catalog)
    hass.data[DOMAIN] = bookmark_store
    bookmark_store.speaker = SpeakerPlayback(hass, entry, bookmark_store)

    async def get_bookmark(_call):
        return {key: bookmark_store.state[key] for key in ("revision", "bookmark")}

    async_register_admin_service(
        hass, DOMAIN, "get_bookmark", get_bookmark, supports_response=SupportsResponse.ONLY
    )
    async_register_admin_service(
        hass, DOMAIN, "resume_on_speaker", bookmark_store.speaker.resume,
        schema=probatio.Schema({probatio.Required("speaker"): cv.entity_id}),
    )
    async_register_admin_service(
        hass, DOMAIN, "resume_on_sonos", bookmark_store.speaker.resume_on_sonos,
        schema=probatio.Schema({
            probatio.Required("speaker"): cv.entity_id,
            probatio.Optional("first_up_next", default=False): cv.boolean,
        }),
    )
    return True


async def async_unload_entry(hass, entry):
    hass.services.async_remove(DOMAIN, "get_bookmark")
    hass.services.async_remove(DOMAIN, "resume_on_speaker")
    hass.services.async_remove(DOMAIN, "resume_on_sonos")
    store = hass.data.pop(DOMAIN, None)
    if store is not None:
        async with store.lock:
            store.active = False
        await store.speaker.stop_tracking()
        async with store.catalog.lock:
            store.catalog.active = False
    return True


async def async_remove_entry(hass, entry):
    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}").async_remove()
    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.catalog").async_remove()


class BookmarkStore:
    def __init__(self, store, state, code_hash, catalog):
        self.store = store
        self.state = state
        self.code_hash = code_hash
        self.catalog = catalog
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


class PairedTobiView(HomeAssistantView):
    # The Tobi code gives access to this integration's data, independently of Home Assistant accounts.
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

    async def _validated_body(self, request, max_bytes, validate):
        size = request.content_length
        if size is None or size > max_bytes:
            raise web.HTTPRequestEntityTooLarge(max_size=max_bytes, actual_size=size or 0)
        try:
            async with asyncio.timeout(5):
                raw = await request.content.readexactly(size)
            return validate(json.loads(raw))
        except (ValueError, UnicodeError, TimeoutError, asyncio.IncompleteReadError, RecursionError):
            raise web.HTTPBadRequest() from None


class BookmarkView(PairedTobiView):
    url = "/api/readtako_podcasts/v1/bookmark"
    name = "api:readtako_podcasts:bookmark"

    async def get(self, request):
        store = self._authorized_store(request)
        return self.json(store.state, headers={"Cache-Control": "no-store"})

    async def post(self, request):
        store = self._authorized_store(request)
        payload = await self._validated_body(request, MAX_BODY_BYTES, validated_payload)
        if self.hass.data.get(DOMAIN) is not store:
            raise web.HTTPForbidden()
        state, status = await store.write(*payload)
        return self.json(state, status_code=status, headers={"Cache-Control": "no-store"})


class CatalogView(PairedTobiView):
    url = "/api/readtako_podcasts/v1/catalog"
    name = "api:readtako_podcasts:catalog"

    async def get(self, request):
        store = self._authorized_store(request)
        return self.json(store.catalog.catalog, headers={"Cache-Control": "no-store"})

    async def post(self, request):
        store = self._authorized_store(request)
        catalog = await self._validated_body(request, CATALOG_BODY_BYTES, validate_catalog)
        if self.hass.data.get(DOMAIN) is not store:
            raise web.HTTPForbidden()
        await store.catalog.write(catalog)
        return web.Response(status=204)
