"""Play a Tobi bookmark on an existing Music Assistant speaker."""

import asyncio
from contextlib import suppress
import logging
import math
from time import monotonic
from uuid import uuid4

from aiohttp import web
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

_LOGGER = logging.getLogger(__name__)
_ACTIVE_STATES = {"playing", "paused"}
_SPEAKER_TYPES = {"player", "stereo_pair", "group", "protocol"}


def _episode_on_queue(queue, item_id):
    return (
        queue is not None
        and queue.active
        and queue.current_item is not None
        and queue.current_item.queue_item_id == item_id
    )


async def _queue_items(queues, player_id):
    items = []
    for offset in range(0, 5000, 500):
        page = await queues.get_queue_items(player_id, limit=500, offset=offset)
        items.extend(page)
        if len(page) < 500:
            return items
    raise ServiceValidationError("That Music Assistant queue is too large for a Tobi handoff.")


class SpeakerPlayback:
    """Track only the Music Assistant queue item started by Tobi."""

    def __init__(self, hass, entry, store):
        self.hass = hass
        self.entry = entry
        self.store = store
        self.lock = asyncio.Lock()
        self.task = None

    async def stop_tracking(self):
        if self.task is not None:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
            self.task = None

    async def resume(self, call):
        speaker_id = call.data["speaker"]
        entity = er.async_get(self.hass).async_get(speaker_id)
        if (
            entity is None
            or entity.domain != "media_player"
            or entity.platform != "music_assistant"
            or not entity.config_entry_id
        ):
            raise ServiceValidationError("Choose a Music Assistant speaker or speaker group.")

        # Home Assistant's existing Music Assistant integration owns the connection.
        from homeassistant.components.music_assistant.helpers import get_music_assistant_client
        from music_assistant_client.exceptions import MusicAssistantClientException
        from music_assistant_models.enums import MediaType, QueueOption
        from music_assistant_models.errors import MusicAssistantError
        from music_assistant_models.media_items import Track

        async with self.lock:
            if not self.store.active:
                raise ServiceValidationError("Tobi Podcasts is unloading.")
            mass = get_music_assistant_client(self.hass, entity.config_entry_id)
            player = mass.players.get(entity.unique_id)
            if not player or not player.available or player.type not in _SPEAKER_TYPES:
                raise ServiceValidationError("That Music Assistant speaker is unavailable.")
            player_id = player.player_id
            queues = mass.player_queues
            if queues.get(player_id) is None:
                raise ServiceValidationError("That speaker has no Music Assistant queue.")

            bookmark = self.store.state["bookmark"]
            revision = self.store.state["revision"]
            episode = (
                self.store.catalog.episodes.get(bookmark["episode_id"])
                if bookmark and not bookmark["completed"] else None
            )
            resume_at = bookmark["position"] if episode is not None else 0
            if episode is None:
                episode = next(iter(self.store.catalog.episodes.values()), None)
            if episode is None:
                raise ServiceValidationError("Sync Tobi on the iPhone to share a playable podcast.")

            try:
                async with asyncio.timeout(25):
                    # Bare URLs without music tags may otherwise be treated as one-shot sound effects.
                    track = await mass.music.get_item(MediaType.TRACK, episode["audio_url"], "builtin")
                    if not isinstance(track, Track) or (resume_at and not track.duration):
                        raise ServiceValidationError("Music Assistant could not load this episode as seekable audio.")

                    allowed_position = int(resume_at)
                    if track.duration:
                        allowed_position = min(allowed_position, max(0, int(track.duration) - 1))
                    previous = {item.queue_item_id for item in await _queue_items(queues, player_id)}
                    # Stage one item without clearing the user's existing queue or starting at zero.
                    await queues.play_media(player_id, track, option=QueueOption.NEXT)
                    candidates = [
                        item for item in await _queue_items(queues, player_id)
                        if item.queue_item_id not in previous
                        and item.media_item is not None
                        and item.media_item.uri == track.uri
                    ]
                    if len(candidates) != 1:
                        raise ServiceValidationError("The speaker queue changed before Tobi could start.")
                    item_id = candidates[0].queue_item_id
                    if self.store.state["revision"] != revision or not self.store.active:
                        with suppress(MusicAssistantError, MusicAssistantClientException):
                            await queues.delete_item(player_id, item_id)
                        raise ServiceValidationError("Tobi's bookmark changed. Run Resume on Music Assistant again.")
                    await queues.play_index(player_id, item_id, seek_position=allowed_position)
                    await self._wait_for_playback(queues, player_id, item_id)
            except (MusicAssistantError, MusicAssistantClientException, TimeoutError) as error:
                raise ServiceValidationError(
                    "Music Assistant could not confirm playback on the selected speaker."
                ) from error

            if not self.store.active:
                return
            await self.stop_tracking()
            self.task = self.entry.async_create_background_task(
                self.hass,
                self._track(queues, player_id, item_id, episode, revision, track.duration or 0),
                f"{self.entry.domain} speaker playback",
            )

    async def _wait_for_playback(self, queues, player_id, item_id):
        for _ in range(40):
            queue = queues.get(player_id)
            if _episode_on_queue(queue, item_id) and queue.state in _ACTIVE_STATES:
                return
            await asyncio.sleep(0.25)
        raise TimeoutError

    async def _track(self, queues, player_id, item_id, episode, revision, duration):
        last_written = None
        last_write_time = 0.0
        last_position = None
        previous_state = None
        while self.store.active and self.store.state["revision"] == revision:
            queue = queues.get(player_id)
            owns_playback = _episode_on_queue(queue, item_id) and queue.state in _ACTIVE_STATES
            if owns_playback:
                position = queue.corrected_elapsed_time
                if math.isfinite(position):
                    last_position = round(min(max(0.0, position), duration or 604800), 2)
            elif last_position is None:
                return

            state = queue.state if owns_playback else "stopped"
            complete = not owns_playback and duration > 0 and last_position >= duration - 2
            now = monotonic()
            changed = (last_position, complete) != last_written
            if last_position is not None and changed and (
                now - last_write_time >= 10 or state != previous_state
            ):
                bookmark = {
                    "episode_id": episode["id"],
                    "title": episode["title"],
                    "position": last_position,
                    "completed": complete,
                }
                try:
                    async with self.lock:
                        snapshot, status = await self.store.write(bookmark, revision, str(uuid4()))
                except (OSError, web.HTTPException):
                    _LOGGER.warning("Tobi could not save the Music Assistant playback position.")
                    return
                if status != 200:
                    return
                revision = snapshot["revision"]
                last_written = (last_position, complete)
                last_write_time = now

            if not owns_playback:
                return
            previous_state = state
            await asyncio.sleep(1)
