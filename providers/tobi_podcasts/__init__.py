"""A Music Assistant podcast source backed by Tobi's Home Assistant library."""

from __future__ import annotations

from asyncio import Lock
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic
import re
from typing import TYPE_CHECKING
from uuid import uuid4

from aiohttp import ClientError, ClientTimeout
from music_assistant_models.enums import ContentType, MediaType, ProviderFeature, StreamType
from music_assistant_models.errors import InvalidProviderURI, MediaNotFoundError, ProviderUnavailableError
from music_assistant_models.media_items import (
    AudioFormat, BrowseFolder, ItemMapping, Podcast, PodcastEpisode, ProviderMapping,
)
from music_assistant_models.streamdetails import StreamDetails
from yarl import URL

from music_assistant.models.music_provider import MusicProvider

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.media_items import MediaItemType
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant

CONF_HOME_ASSISTANT_URL = "home_assistant_url"
CONF_PAIRING_CODE = "pairing_code"
API_PATH = "/api/readtako_podcasts/v1"
SUPPORTED_FEATURES = {ProviderFeature.BROWSE, ProviderFeature.LIBRARY_PODCASTS}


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
    """Create the source for a paired Tobi library."""
    return TobiPodcastProvider(mass, manifest, config, SUPPORTED_FEATURES)


class TobiPodcastProvider(MusicProvider):
    """Browse the catalog and share progress through Home Assistant."""

    @property
    def is_streaming_provider(self) -> bool:
        return False

    async def handle_async_init(self) -> None:
        """Validate pairing and load the library shared by Tobi."""
        address = str(self.get_setup_value(CONF_HOME_ASSISTANT_URL) or "").strip()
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
        self._base = base
        self._code = str(self.get_setup_value(CONF_PAIRING_CODE) or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", self._code):
            raise InvalidProviderURI("Enter the pairing code from Tobi.")
        self._bookmark_lock = Lock()
        self._playback: Playback | None = None
        self._catalog_lock = Lock()
        self._catalog: dict | None = None
        self._catalog_until = 0.0
        await self._load_catalog()

    async def _load_catalog(self) -> dict:
        async with self._catalog_lock:
            if self._catalog is not None and monotonic() < self._catalog_until:
                return self._catalog
            _, catalog = await self._request("catalog")
            if not isinstance(catalog.get("shows"), list) or not isinstance(catalog.get("episodes"), list):
                raise ProviderUnavailableError("Home Assistant did not return a Tobi podcast library.")
            self._catalog = catalog
            self._catalog_until = monotonic() + 2
            return catalog

    def _podcast(self, show: dict) -> Podcast:
        return Podcast(
            item_id=show["id"], provider=self.instance_id, name=show["title"],
            provider_mappings={
                ProviderMapping(item_id=show["id"], provider_domain=self.domain, provider_instance=self.instance_id)
            },
        )

    def _episode(self, episode: dict, show: dict, position: int) -> PodcastEpisode:
        item = PodcastEpisode(
            item_id=episode["id"], provider=self.instance_id, name=episode["title"],
            duration=episode["duration"], position=position,
            podcast=ItemMapping(
                item_id=show["id"], name=show["title"], media_type=MediaType.PODCAST,
                provider=self.instance_id,
            ),
            provider_mappings={
                ProviderMapping(
                    item_id=episode["id"], provider_domain=self.domain,
                    provider_instance=self.instance_id, url=episode["audio_url"],
                )
            },
        )
        item.metadata.release_date = datetime.fromtimestamp(episode["published"], tz=UTC)
        return item

    async def get_library_podcasts(self) -> AsyncGenerator[Podcast]:
        catalog = await self._load_catalog()
        for show in catalog["shows"]:
            yield self._podcast(show)

    def _find(self, items, item_id):
        item = next((item for item in items if item["id"] == item_id), None)
        if item is None:
            raise MediaNotFoundError("Tobi has removed this item from the shared library.")
        return item

    async def get_podcast(self, prov_podcast_id: str) -> Podcast:
        catalog = await self._load_catalog()
        return self._podcast(self._find(catalog["shows"], prov_podcast_id))

    async def get_podcast_episodes(self, prov_podcast_id: str) -> AsyncGenerator[PodcastEpisode]:
        catalog = await self._load_catalog()
        show = self._find(catalog["shows"], prov_podcast_id)
        episodes = sorted(
            (item for item in catalog["episodes"] if item["show_id"] == prov_podcast_id),
            key=lambda item: item["published"],
        )
        for position, episode in reversed(list(enumerate(episodes, start=1))):
            yield self._episode(episode, show, position)

    async def get_podcast_episode(self, prov_episode_id: str) -> PodcastEpisode:
        catalog = await self._load_catalog()
        episode = self._find(catalog["episodes"], prov_episode_id)
        show = self._find(catalog["shows"], episode["show_id"])
        return self._episode(episode, show, 0)

    async def browse(self, path: str) -> list[Podcast | PodcastEpisode | BrowseFolder]:
        suffix = path.split("://", 1)[-1]
        catalog = await self._load_catalog()
        if suffix == "up-next":
            shows = {show["id"]: show for show in catalog["shows"]}
            return [
                self._episode(episode, shows[episode["show_id"]], index)
                for index, episode in enumerate(catalog["episodes"], start=1)
            ]
        if suffix:
            return [episode async for episode in self.get_podcast_episodes(suffix)]
        return [
            BrowseFolder(item_id="up-next", provider=self.instance_id, name="Up Next"),
            *(self._podcast(show) for show in catalog["shows"]),
        ]

    async def get_stream_details(self, item_id: str, media_type: MediaType) -> StreamDetails:
        if media_type != MediaType.PODCAST_EPISODE:
            raise MediaNotFoundError("Select a Tobi episode to play.")
        catalog = await self._load_catalog()
        episode = self._find(catalog["episodes"], item_id)
        return StreamDetails(
            provider=self.instance_id, item_id=item_id, media_type=media_type,
            stream_type=StreamType.HTTP, path=episode["audio_url"],
            audio_format=AudioFormat(content_type=ContentType.try_parse(episode["audio_url"])),
            duration=episode["duration"] or None,
            can_seek=True, allow_seek=True,
        )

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
        if not bookmark or bookmark["episode_id"] != item_id:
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

        episode_id = prov_item_id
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
        status, snapshot = await self._request("bookmark", update)
        if type(snapshot.get("revision")) is not int:
            raise ProviderUnavailableError("Home Assistant did not return a Tobi bookmark.")
        return status, snapshot

    async def _request(self, resource: str, update: dict | None = None) -> tuple[int, dict]:
        async with self.mass.http_session.request(
            "GET" if update is None else "POST",
            self._base.with_path(f"{API_PATH}/{resource}"),
            headers={"Authorization": f"Bearer {self._code}"},
            json=update,
            allow_redirects=False,
            timeout=ClientTimeout(total=8),
        ) as response:
            if response.status == 404 and resource == "catalog":
                raise ProviderUnavailableError("Update the Tobi Podcasts integration in Home Assistant.")
            if response.status not in ({200} if update is None else {200, 409}):
                raise ProviderUnavailableError(f"Home Assistant rejected or could not read the Tobi {resource}.")
            data = await response.json()
            if not isinstance(data, dict):
                raise ProviderUnavailableError(f"Home Assistant did not return a Tobi {resource}.")
            return response.status, data
