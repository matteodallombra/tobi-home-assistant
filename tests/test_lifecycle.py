"""Exercise a real Home Assistant runtime without a live instance.

Run with Home Assistant installed and TMPDIR pointing at disposable storage.
"""

import asyncio
import json
from pathlib import Path
import secrets
import shutil
import socket
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from aiohttp import ClientSession
from homeassistant import bootstrap, loader
from homeassistant.components.automation import DATA_COMPONENT as AUTOMATION_COMPONENT, async_process_config
from homeassistant.components.automation.config import async_validate_config
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.components.media_source import Unresolvable, async_browse_media, async_resolve_media
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

DOMAIN = "readtako_podcasts"
SOURCE = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN


class IntegrationLifecycle(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = TemporaryDirectory(prefix="tobi-ha-")
        self.addCleanup(self.directory.cleanup)
        self.addCleanup(self.unmount_config)
        self.path = Path(self.directory.name)
        (self.path / "configuration.yaml").write_text("homeassistant:\n")
        (self.path / ".storage").mkdir()
        self.sentinel = self.path / ".storage" / "unrelated_component"
        self.sentinel.write_text("unrelated data")
        shutil.copytree(SOURCE, self.path / "custom_components" / DOMAIN)
        self.hass = None
        self.addAsyncCleanup(self.stop)
        self.code = secrets.token_hex(32)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        await self.start()

    async def start(self):
        self.hass = HomeAssistant(str(self.path))
        loader.async_setup(self.hass)
        result = await bootstrap.async_from_config_dict(
            {
                "http": {"server_host": "127.0.0.1", "server_port": self.port, "login_attempts_threshold": 1},
                "media_source": {},
                "brands": {},
            },
            self.hass,
        )
        self.assertIs(result, self.hass)
        await self.hass.async_start()
        await self.hass.async_block_till_done()
        self.assertIsNotNone(self.hass.http)
        self.url = f"http://127.0.0.1:{self.port}/api/{DOMAIN}/v1/bookmark"

    async def stop(self):
        if self.hass is not None:
            await self.hass.async_stop()
            self.hass = None

    def unmount_config(self):
        package = f"custom_components.{DOMAIN}"
        for name in tuple(sys.modules):
            if name in ("custom_components", package) or name.startswith(package + "."):
                sys.modules.pop(name)

    async def test_sonos_resume_and_up_next(self):
        hass = self.hass
        flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        result = await hass.config_entries.flow.async_configure(flow["flow_id"], {"pairing_code": self.code})
        self.assertEqual(result["type"], "create_entry")
        await hass.async_block_till_done()

        speaker = er.async_get(hass).async_get_or_create(
            "media_player", "sonos", "tobi-fixture", suggested_object_id="ensuite_fixture"
        ).entity_id
        features = int(MediaPlayerEntityFeature.PLAY_MEDIA | MediaPlayerEntityFeature.SEEK)
        commands = []

        def set_player(state, url=None, position=None):
            hass.states.async_set(speaker, state, {
                "supported_features": features, "media_content_id": url,
                "media_position": position, "media_duration": 2000,
            })

        async def play(call):
            self.assertEqual(call.data["entity_id"], speaker)
            url = call.data["media_content_id"]
            commands.append(("play", url))
            set_player("playing", url, 0)

        async def seek(call):
            self.assertEqual(call.data["entity_id"], speaker)
            position = call.data["seek_position"]
            commands.append(("seek", position))
            set_player("playing", hass.states.get(speaker).attributes["media_content_id"], position)

        hass.services.async_register("media_player", "play_media", play)
        hass.services.async_register("media_player", "media_seek", seek)
        set_player("idle")

        show_id = str(uuid4())
        top_id, other_id = "a" * 64, "b" * 64
        top_url, other_url = "https://example.net/top.mp3", "https://example.net/other.mp3"
        headers = {"Authorization": f"Bearer {self.code}"}
        catalog = {
            "shows": [{"id": show_id, "title": "Test show"}],
            "episodes": [
                {"id": key, "show_id": show_id, "title": title, "audio_url": url, "duration": 2000, "published": 0}
                for key, title, url in ((top_id, "Top episode", top_url), (other_id, "Other episode", other_url))
            ],
        }
        async with ClientSession(headers=headers) as client:
            async def get_bookmark():
                async with client.get(self.url) as response:
                    self.assertEqual(response.status, 200)
                    return await response.json()

            async def phone_position(key, title, position):
                async with client.post(self.url, json={
                    "base_revision": (await get_bookmark())["revision"], "operation_id": str(uuid4()),
                    "bookmark": {"episode_id": key, "title": title, "position": position, "completed": False},
                }) as response:
                    self.assertEqual(response.status, 200)

            async with client.post(self.url.removesuffix("bookmark") + "catalog", json=catalog) as response:
                self.assertEqual(response.status, 204)
            await phone_position(top_id, "Top episode", 487)

            with self.assertRaises(ServiceValidationError):
                await hass.services.async_call(DOMAIN, "resume_on_sonos", {"speaker": "media_player.unrelated"}, blocking=True)
            self.assertEqual(commands, [])
            action = {"speaker": speaker, "first_up_next": True}
            switch = "switch.tobi_button_fixture"
            hass.states.async_set(switch, "off")
            automation = {
                "id": "tobi_button_fixture", "alias": "Resume Tobi on press",
                "triggers": [{"trigger": "state", "entity_id": switch, "from": "off", "to": "on"}],
                "actions": [{"action": f"{DOMAIN}.resume_on_sonos", "data": action}],
            }
            self.assertTrue(await async_setup_component(hass, "automation", {}))
            config = await async_validate_config(hass, {"automation": [automation]})
            await async_process_config(hass, config, hass.data[AUTOMATION_COMPONENT])
            await hass.async_block_till_done()
            automations = hass.states.async_all("automation")
            self.assertEqual([state.state for state in automations], ["on"], automations)
            hass.states.async_set(switch, "on")
            async with asyncio.timeout(4):
                while len(commands) < 2:
                    await asyncio.sleep(0.1)
            self.assertEqual(commands, [("play", top_url), ("seek", 487)])
            set_player("paused", top_url, 510)
            async with asyncio.timeout(4):
                while (await get_bookmark())["bookmark"]["position"] != 510:
                    await asyncio.sleep(0.1)

            await phone_position(other_id, "Other episode", 92)
            set_player("idle")
            await hass.services.async_call(DOMAIN, "resume_on_sonos", action, blocking=True)
            self.assertEqual(commands[2:], [("play", top_url)])
            async with asyncio.timeout(4):
                while (await get_bookmark())["bookmark"]["episode_id"] != top_id:
                    await asyncio.sleep(0.1)

            await phone_position(other_id, "Other episode", 92)
            await hass.services.async_call(DOMAIN, "resume_on_sonos", {"speaker": speaker}, blocking=True)
            self.assertEqual(commands[3:], [("play", other_url), ("seek", 92)])

    async def test_bookmark_isolated_across_setup_restart_and_removal(self):
        flow = await self.hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        invalid = await self.hass.config_entries.flow.async_configure(
            flow["flow_id"], {"pairing_code": "too-short"}
        )
        self.assertEqual(invalid["errors"], {"pairing_code": "invalid_code"})
        result = await self.hass.config_entries.flow.async_configure(
            flow["flow_id"], {"pairing_code": self.code}
        )
        self.assertEqual(result["type"], "create_entry")
        entry_id = result["result"].entry_id
        self.assertNotIn(self.code, json.dumps(dict(result["result"].data)))
        await self.hass.async_block_till_done()

        headers = {"Authorization": f"Bearer {self.code}"}
        bookmark = dict(episode_id="e" * 64, title="Test episode", position=92.75, completed=False)
        first = dict(base_revision=0, operation_id=str(uuid4()), bookmark=bookmark)
        catalog_url = self.url.removesuffix("bookmark") + "catalog"
        show_id = str(uuid4())
        episode = {
            "id": "e" * 64, "show_id": show_id, "title": "Test episode",
            "audio_url": "https://example.net/audio.mp3", "duration": 120, "published": 0,
        }
        other = {
            **episode, "id": "f" * 64, "title": "Earlier in the queue",
            "audio_url": "https://example.net/stream?episode=other",
        }
        catalog = {"shows": [{"id": show_id, "title": "Test show"}], "episodes": [other, episode]}
        async with ClientSession() as client:
            base = self.url.split("/api/", 1)[0]
            for filename in ("icon.png", "icon@2x.png"):
                async with client.get(
                    f"{base}/api/brands/integration/{DOMAIN}/{filename}",
                    params={"token": self.hass.data["brands"][-1], "placeholder": "no"},
                ) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(await response.read(), (SOURCE / "brand" / filename).read_bytes())
            async with client.get(catalog_url) as response:
                self.assertEqual(response.status, 403)
            async with client.post(catalog_url, headers=headers, json=catalog) as response:
                self.assertEqual(response.status, 204)
            invalid_catalog = {**catalog, "episodes": [{**episode, "audio_url": "file:///media/file"}]}
            async with client.post(catalog_url, headers=headers, json=invalid_catalog) as response:
                self.assertEqual(response.status, 400)
            async with client.get(catalog_url, headers=headers) as response:
                self.assertEqual(await response.json(), catalog)
            async with client.get(self.url) as response:
                self.assertEqual(response.status, 403)
            async with client.get(self.url, headers={"Authorization": "Bearer " + "a" * 64}) as response:
                self.assertEqual(response.status, 403)
            async with client.get(self.url, headers=headers) as response:
                self.assertEqual(response.status, 200)
                self.assertIsNone((await response.json())["bookmark"])
            async with client.post(self.url, headers=headers, json=first) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual((await response.json())["bookmark"], bookmark)
            async with client.post(self.url, headers=headers, json=first) as response:
                self.assertEqual((await response.json())["revision"], 1)
            invalid = {**first, "bookmark": {**bookmark, "position": -1}}
            async with client.post(self.url, headers=headers, json=invalid) as response:
                self.assertEqual(response.status, 400)
            async with client.post(self.url, headers=headers, data=b"x" * 17_000) as response:
                self.assertEqual(response.status, 413)
            rewind = dict(base_revision=1, operation_id=str(uuid4()), bookmark={**bookmark, "position": 57.25})
            async with client.post(self.url, headers=headers, json=rewind) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual((await response.json())["bookmark"]["position"], 57.25)
            stale = {**first, "operation_id": str(uuid4())}
            async with client.post(self.url, headers=headers, json=stale) as response:
                self.assertEqual(response.status, 409)
                self.assertEqual((await response.json())["bookmark"]["position"], 57.25)

        await self.stop()
        await self.start()

        saved = await self.hass.services.async_call(DOMAIN, "get_bookmark", {}, blocking=True, return_response=True)
        self.assertEqual(saved["revision"], 2)
        self.assertEqual(saved["bookmark"]["position"], 57.25)
        root = f"media-source://{DOMAIN}"
        media = await async_browse_media(self.hass, root)
        self.assertEqual([item.title for item in media.children], ["Up Next", "Test show"])
        queue = await async_browse_media(self.hass, root + "/up-next")
        self.assertEqual([item.title for item in queue.children], ["Earlier in the queue", "Test episode"])
        for url, count in ((root, 2), (root + "/up-next", 2), (root + f"/show/{show_id}", 2)):
            # Core's Sonos media browser accepts audio MIME types for playable items.
            filtered = await async_browse_media(
                self.hass, url, content_filter=lambda item: item.media_content_type.startswith("audio/")
            )
            self.assertEqual(len(filtered.children), count)
            self.assertEqual(filtered.not_shown, 0)
        self.assertEqual([item.media_content_type for item in queue.children], ["audio/mpeg", "audio/mpeg"])
        resolved = await async_resolve_media(self.hass, root + "/episode/" + episode["id"], None)
        self.assertEqual(resolved.url, episode["audio_url"])
        async with ClientSession() as client:
            async with client.post(catalog_url, headers=headers, json={**catalog, "episodes": [other]}) as response:
                self.assertEqual(response.status, 204)
        with self.assertRaises(Unresolvable):
            await async_resolve_media(self.hass, root + "/episode/" + episode["id"], None)

        store_path = self.path / ".storage" / f"{DOMAIN}.{entry_id}"
        catalog_path = store_path.with_suffix(store_path.suffix + ".catalog")
        self.assertTrue(store_path.is_file())
        self.assertTrue(catalog_path.is_file())
        result = await self.hass.config_entries.async_remove(entry_id)
        self.assertTrue(result["require_restart"] is False)
        async with ClientSession() as client:
            async with client.get(self.url, headers=headers) as response:
                self.assertEqual(response.status, 403)
        self.assertFalse(self.hass.services.has_service(DOMAIN, "get_bookmark"))
        self.assertFalse(self.hass.services.has_service(DOMAIN, "resume_on_speaker"))
        self.assertFalse(self.hass.services.has_service(DOMAIN, "resume_on_sonos"))
        self.assertFalse(store_path.exists())
        self.assertFalse(catalog_path.exists())
        self.assertEqual(self.sentinel.read_text(), "unrelated data")
        self.assertFalse((self.path / "ip_bans.yaml").exists())


if __name__ == "__main__":
    unittest.main()
