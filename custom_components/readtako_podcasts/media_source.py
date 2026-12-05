"""Browse Tobi's synchronized library from Home Assistant's Media panel."""

from mimetypes import guess_type
from urllib.parse import urlsplit

from homeassistant.components.media_player import BrowseError, MediaClass, MediaType
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    PlayMedia,
    Unresolvable,
)

from .catalog import EMPTY_CATALOG
from .const import DOMAIN


def _episode_mime_type(url):
    mime, _ = guess_type(urlsplit(url).path)
    return mime if mime and mime.startswith("audio/") else "audio/mpeg"


async def async_get_media_source(hass):
    return TobiMediaSource(hass)


class TobiMediaSource(MediaSource):
    name = "Tobi Podcasts"

    def __init__(self, hass):
        super().__init__(DOMAIN)
        self.hass = hass

    async def async_resolve_media(self, item):
        store = self.hass.data.get(DOMAIN)
        key = (item.identifier or "").removeprefix("episode/")
        episode = store.catalog.episodes.get(key) if store else None
        if episode is None:
            raise Unresolvable("This episode is no longer in Tobi's playable library.")
        url = episode["audio_url"]
        return PlayMedia(url, _episode_mime_type(url))

    async def async_browse_media(self, item):
        store = self.hass.data.get(DOMAIN)
        catalog = store.catalog.catalog if store else EMPTY_CATALOG
        identifier = item.identifier or ""
        if not identifier:
            shows = [self._folder(f"show/{show['id']}", show["title"]) for show in catalog["shows"]]
            return self._folder(None, self.name, [self._folder("up-next", "Up Next"), *shows])

        if identifier == "up-next":
            return self._folder(identifier, "Up Next", self._episodes(catalog["episodes"]))

        show = next(
            (show for show in catalog["shows"] if identifier == f"show/{show['id']}"), None
        )
        if show is None:
            raise BrowseError("This podcast is no longer in Tobi.")
        episodes = [episode for episode in catalog["episodes"] if episode["show_id"] == show["id"]]
        return self._folder(identifier, show["title"], self._episodes(episodes))

    def _folder(self, identifier, title, children=None):
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=identifier,
            title=title,
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.MUSIC,
            can_play=False,
            can_expand=True,
            children=children,
        )

    def _episodes(self, episodes):
        return [
            BrowseMediaSource(
                domain=DOMAIN,
                identifier=f"episode/{episode['id']}",
                title=episode["title"],
                media_class=MediaClass.EPISODE,
                media_content_type=_episode_mime_type(episode["audio_url"]),
                can_play=True,
                can_expand=False,
            )
            for episode in episodes
        ]
