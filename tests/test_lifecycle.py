"""Exercise a real Home Assistant runtime without a live instance.

Run with Home Assistant installed and TMPDIR pointing at disposable storage.
"""

import json
from pathlib import Path
import secrets
import shutil
import socket
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from aiohttp import ClientSession
from homeassistant import bootstrap, loader
from homeassistant.components.media_source import Unresolvable, async_browse_media, async_resolve_media
from homeassistant.core import HomeAssistant

DOMAIN = "readtako_podcasts"
SOURCE = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN


class IntegrationLifecycle(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = TemporaryDirectory(prefix="tobi-ha-")
        self.addCleanup(self.directory.cleanup)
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
        other = {**episode, "id": "f" * 64, "title": "Earlier in the queue"}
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
        self.assertFalse(store_path.exists())
        self.assertFalse(catalog_path.exists())
        self.assertEqual(self.sentinel.read_text(), "unrelated data")
        self.assertFalse((self.path / "ip_bans.yaml").exists())


if __name__ == "__main__":
    unittest.main()
