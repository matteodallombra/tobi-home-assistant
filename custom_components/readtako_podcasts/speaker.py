"""Play and track the shared Tobi bookmark on a selected speaker."""

import asyncio
from contextlib import suppress
import logging
import math
from time import monotonic
from uuid import uuid4

from aiohttp import web
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import async_update_entity
from homeassistant.util import dt as dt_util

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
    """Track only the playback started by the current Tobi handoff."""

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

            episode, resume_at, revision = self._selection()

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

                    def sample():
                        queue = queues.get(player_id)
                        if _episode_on_queue(queue, item_id) and queue.state in _ACTIVE_STATES:
                            return queue.state, queue.corrected_elapsed_time
                        return None, None

                    await self._wait_until(lambda: sample()[0] is not None)
            except (MusicAssistantError, MusicAssistantClientException, TimeoutError) as error:
                raise ServiceValidationError(
                    "Music Assistant could not confirm playback on the selected speaker."
                ) from error

            await self._start_tracking(sample, episode, revision, track.duration or 0)

    async def resume_on_sonos(self, call):
        speaker = call.data["speaker"]
        entity = er.async_get(self.hass).async_get(speaker)
        if entity is None or entity.domain != "media_player" or entity.platform != "sonos":
            raise ServiceValidationError("Choose a speaker from Home Assistant's Sonos integration.")

        async with self.lock:
            if not self.store.active:
                raise ServiceValidationError("Tobi Podcasts is unloading.")
            episode, resume_at, revision = self._selection(first_up_next=call.data["first_up_next"])
            state = self.hass.states.get(speaker)
            if state is None or state.state in ("unavailable", "unknown"):
                raise ServiceValidationError("That Sonos speaker is unavailable.")
            if resume_at and not state.attributes.get("supported_features", 0) & MediaPlayerEntityFeature.SEEK:
                raise ServiceValidationError("That Sonos speaker does not report seek support.")

            url = episode["audio_url"]

            def current():
                state = self.hass.states.get(speaker)
                if state and state.state in _ACTIVE_STATES and state.attributes.get("media_content_id") == url:
                    return state
                return None

            def sample():
                state = current()
                if state is None:
                    return None, None
                position = state.attributes.get("media_position")
                updated = state.attributes.get("media_position_updated_at")
                if position is not None and state.state == "playing" and updated is not None:
                    if isinstance(updated, str):
                        updated = dt_util.parse_datetime(updated)
                    if updated is not None and updated.tzinfo is not None:
                        position += max(0.0, (dt_util.utcnow() - updated).total_seconds())
                return state.state, position

            try:
                async with asyncio.timeout(25):
                    if current() is None:
                        await self.hass.services.async_call("media_player", "play_media", {
                            "entity_id": speaker, "media_content_id": url, "media_content_type": "music",
                        }, blocking=True)
                        await self._wait_until(lambda: current() is not None)
                    elif current().state == "paused":
                        await self.hass.services.async_call(
                            "media_player", "media_play", {"entity_id": speaker}, blocking=True,
                        )
                    state = current()
                    if state is None:
                        raise ServiceValidationError("The Sonos speaker changed playback before Tobi could resume.")
                    duration = state.attributes.get("media_duration") or episode["duration"]
                    if resume_at:
                        if self.store.state["revision"] != revision or not self.store.active:
                            raise ServiceValidationError("Tobi's bookmark changed. Run Resume Tobi on Sonos again.")
                        position = int(resume_at)
                        if duration:
                            position = min(position, max(0, int(duration) - 1))
                        await self.hass.services.async_call("media_player", "media_seek", {
                            "entity_id": speaker, "seek_position": position,
                        }, blocking=True)

                        def at_bookmark():
                            state = current()
                            reported = state.attributes.get("media_position") if state else None
                            return reported is not None and position - 1 <= reported <= position + 3

                        if not at_bookmark():
                            await async_update_entity(self.hass, speaker)
                            await self._wait_until(at_bookmark)
            except TimeoutError as error:
                raise ServiceValidationError("Sonos did not confirm playback at the saved position.") from error

            await self._start_tracking(sample, episode, revision, duration)

    def _selection(self, *, first_up_next=False):
        bookmark = self.store.state["bookmark"]
        revision = self.store.state["revision"]
        episodes = self.store.catalog.episodes
        episode = episodes.get(bookmark["episode_id"]) if bookmark and not bookmark["completed"] else None
        if episode is None or first_up_next:
            episode = next(iter(episodes.values()), None)
        if episode is None:
            raise ServiceValidationError("Sync Tobi on the iPhone to share a playable podcast.")
        has_bookmark = bookmark and not bookmark["completed"] and bookmark["episode_id"] == episode["id"]
        return episode, bookmark["position"] if has_bookmark else 0, revision

    async def _start_tracking(self, sample, episode, revision, duration):
        if not self.store.active:
            return
        await self.stop_tracking()
        self.task = self.entry.async_create_background_task(
            self.hass, self._track(sample, episode, revision, duration),
            f"{self.entry.domain} speaker playback",
        )

    async def _wait_until(self, condition):
        for _ in range(40):
            if condition():
                return
            await asyncio.sleep(0.25)
        raise TimeoutError

    async def _track(self, sample, episode, revision, duration):
        last_written = None
        last_write_time = 0.0
        last_position = None
        previous_state = None
        while self.store.active and self.store.state["revision"] == revision:
            state, position = sample()
            owns_playback = state is not None
            if owns_playback and position is not None and math.isfinite(position):
                last_position = round(min(max(0.0, position), duration or 604800), 2)
            elif not owns_playback and last_position is None:
                return

            state = state if owns_playback else "stopped"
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
                    _LOGGER.warning("Tobi could not save the speaker playback position.")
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
