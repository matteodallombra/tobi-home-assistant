"""A Music Assistant podcast source backed by Tobi's Home Assistant bookmark."""

from __future__ import annotations

from asyncio import Lock
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import re
from typing import TYPE_CHECKING
from uuid import uuid4

from aiohttp import ClientError, ClientTimeout
from music_assistant_models.enums import MediaType
from music_assistant_models.errors import InvalidProviderURI, ProviderUnavailableError
from music_assistant_models.media_items import PodcastEpisode
from yarl import URL

from music_assistant.providers.podcastfeed import (
    CONF_FEED_URL,
    SUPPORTED_FEATURES,
    PodcastMusicprovider,
)

if TYPE_CHECKING:
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.media_items import MediaItemType
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant

CONF_HOME_ASSISTANT_URL = "home_assistant_url"
CONF_PAIRING_CODE = "pairing_code"
BOOKMARK_PATH = "/api/readtako_podcasts/v1/bookmark"


@dataclass
class Playback:
    """Track the revision claimed at the start of one Music Assistant playback."""

    episode_id: str
    revision: int
    pending: dict | None = None
    latest: dict | None = None
    conflicted: bool = False
    stopped: bool = False


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> TobiPodcastProvider:
    """Create the source using Music Assistant's native podcast feed handling."""
    return TobiPodcastProvider(mass, manifest, config, SUPPORTED_FEATURES)


class TobiPodcastProvider(PodcastMusicprovider):
    """Browse RSS episodes and share progress through the Tobi bookmark API."""

    async def handle_async_init(self) -> None:
        """Validate pairing before Music Assistant imports the feed."""
        address = str(self.get_setup_value(CONF_HOME_ASSISTANT_URL) or "").strip()
        feed = URL(str(self.get_setup_value(CONF_FEED_URL) or "").strip())
        base = URL(address)
        loopback = base.host in {"localhost", "127.0.0.1", "::1"}
        if (
            not base.host
            or (base.scheme != "https" and not (base.scheme == "http" and loopback and self.mass.dev_mode))
            or base.user is not None
            or base.password is not None
            or base.path != "/"
            or base.query_string
            or base.fragment
        ):
            raise InvalidProviderURI("Enter the base HTTPS address of Home Assistant.")
        if feed.scheme not in {"http", "https"} or not feed.host or feed.user is not None:
            raise InvalidProviderURI("Enter a public podcast RSS feed URL.")
        self._endpoint = base.with_path(BOOKMARK_PATH)
        self._code = str(self.get_setup_value(CONF_PAIRING_CODE) or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", self._code):
            raise InvalidProviderURI("Enter the pairing code from Tobi.")
        self._bookmark_lock = Lock()
        self._playback: Playback | None = None
        await self._bookmark_request()
        await super().handle_async_init()

    def _episode_key(self, item_id: str) -> str:
        """Match Tobi's SHA-256 of an RSS GUID or its enclosure URL."""
        return sha256(item_id.strip().encode()).hexdigest()

    async def get_resume_position(
        self, item_id: str, media_type: MediaType
    ) -> tuple[bool, int, datetime | None]:
        """Use the shared bookmark, including a newer rewind from the phone."""
        if media_type != MediaType.PODCAST_EPISODE:
            raise NotImplementedError
        try:
            _, snapshot = await self._bookmark_request()
        except (ClientError, TimeoutError, ProviderUnavailableError, ValueError):
            raise NotImplementedError from None

        bookmark = snapshot["bookmark"]
        if not bookmark or bookmark["episode_id"] != self._episode_key(item_id):
            return False, 0, None
        timestamp = snapshot.get("updated_at")
        return (
            bookmark["completed"],
            round(bookmark["position"] * 1000),
            datetime.fromisoformat(timestamp) if timestamp else None,
        )

    async def on_played(
        self,
        media_type: MediaType,
        prov_item_id: str,
        fully_played: bool,
        position: int,
        media_item: MediaItemType,
        is_playing: bool = False,
    ) -> None:
        """Send active playback and its final position back to Tobi."""
        if media_type != MediaType.PODCAST_EPISODE or not isinstance(media_item, PodcastEpisode):
            return

        episode_id = self._episode_key(prov_item_id)
        async with self._bookmark_lock:
            try:
                await self._record(episode_id, media_item, position, fully_played, is_playing)
            except (ClientError, TimeoutError, ProviderUnavailableError, ValueError):
                self.logger.warning("Tobi bookmark sync failed. A later playback report can retry it.")

    async def _record(
        self, episode_id: str, episode: PodcastEpisode, position: int,
        fully_played: bool, is_playing: bool,
    ) -> None:
        play = self._playback
        if play is not None and play.stopped:
            await self._flush(play)
            self._playback = play = None
        if play is None:
            # Ignore reports for an episode we never played, such as manual played flags.
            if not is_playing:
                return
            _, snapshot = await self._bookmark_request()
            self._playback = play = Playback(episode_id, snapshot["revision"])
        if play.episode_id != episode_id:
            return
        play.stopped = not is_playing

        duration = episode.duration or 0
        # Music Assistant may report fully_played for a skipped episode.
        completed = fully_played and duration > 0 and position >= duration * 0.95
        play.latest = {
            "episode_id": episode_id,
            "title": episode.name.strip()[:256] or "Podcast episode",
            "position": max(0, min(position, 604800)),
            "completed": completed,
        }
        await self._flush(play)
        if not is_playing:
            self._playback = None

    async def _flush(self, play: Playback) -> None:
        """Retry the same operation before sending a newer observation."""
        if play.pending is not None:
            await self._send_update(play)
        if not play.conflicted and play.latest is not None:
            play.pending = {
                "base_revision": play.revision,
                "operation_id": str(uuid4()),
                "bookmark": play.latest,
            }
            play.latest = None
            await self._send_update(play)

    async def _send_update(self, play: Playback) -> None:
        assert play.pending is not None
        status, snapshot = await self._bookmark_request(play.pending)
        play.pending = None
        if status == 409:
            play.conflicted = True
        else:
            play.revision = snapshot["revision"]

    async def _bookmark_request(self, update: dict | None = None) -> tuple[int, dict]:
        async with self.mass.http_session.request(
            "GET" if update is None else "POST",
            self._endpoint,
            headers={"Authorization": f"Bearer {self._code}"},
            json=update,
            allow_redirects=False,
            timeout=ClientTimeout(total=8),
        ) as response:
            if response.status not in ({200} if update is None else {200, 409}):
                raise ProviderUnavailableError("Home Assistant rejected or could not read the Tobi bookmark.")
            snapshot = await response.json()
            if not isinstance(snapshot, dict) or type(snapshot.get("revision")) is not int:
                raise ProviderUnavailableError("Home Assistant did not return a Tobi bookmark.")
            return response.status, snapshot
