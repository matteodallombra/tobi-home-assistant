"""Exercise the live handoff through stock Music Assistant and its HA integration.

Run in the Home Assistant Core 2026.11.3 environment with music-assistant-client
installed. TOBI_MA_PYTHON and TOBI_MA_SOURCE point to a disposable Music Assistant
2.10.15 environment and source tree. The only speaker is Music Assistant's demo
player, on loopback, with a synthetic test episode.
"""

import asyncio
import json
import os
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from types import MappingProxyType
from unittest.mock import patch
from uuid import uuid4
import wave

from aiohttp import ClientSession, web

SPEAKER = "tobi-test-speaker"
EPISODE_ID = "e" * 64
OTHER_ID = "f" * 64
SHOW_ID = "b943edb8-bf69-4e64-8a30-eb9f1ea22483"


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


async def serve_music_assistant():
    from music_assistant import MusicAssistant
    from music_assistant.controllers.discovery.controller import DiscoveryController
    from music_assistant.providers._demo_player_provider.player import DemoPlayer
    from music_assistant_models.auth import UserRole
    from music_assistant_models.enums import PlayerFeature
    from zeroconf.asyncio import AsyncZeroconf

    async def no_discovery(self, config):
        self.config = config
        self._aiozc = AsyncZeroconf(interfaces=["127.0.0.1"])

    with TemporaryDirectory(prefix="tobi-live-ma-") as directory:
        root = Path(directory)
        audio_path = root / "episode.wav"
        with wave.open(str(audio_path), "wb") as wav:
            wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            wav.writeframes(bytes(120 * 8000 * 2))

        async def enclosure(_request):
            return web.FileResponse(audio_path)

        app = web.Application()
        app.router.add_get("/episode.wav", enclosure)
        app.router.add_get("/other.wav", enclosure)
        runner = web.AppRunner(app)
        await runner.setup()
        audio_port = free_port()
        await web.TCPSite(runner, "127.0.0.1", audio_port).start()
        web_port = free_port()
        core = {
            "webserver": {"values": {"bind_ip": "127.0.0.1", "bind_port": web_port}},
            "streams": {"values": {"bind_ip": "127.0.0.1", "bind_port": free_port()}},
        }
        (root / "settings.json").write_text(json.dumps({"core": core}))
        cache = root / "cache"
        cache.mkdir()
        mass = MusicAssistant(str(root), str(cache), safe_mode=True)
        try:
            with patch.object(DiscoveryController, "setup", no_discovery):
                await mass.start()
            flow = await mass.config.setup_provider("_demo_player_provider")
            provider = mass.get_provider(flow.result["instance_id"])
            assert provider is not None
            speaker = DemoPlayer(provider, SPEAKER)
            speaker._attr_supported_features.add(PlayerFeature.PAUSE)
            await mass.players.register(speaker)
            user = await mass.webserver.auth.create_user("tobi-test-user", role=UserRole.ADMIN)
            token = await mass.webserver.auth.create_token(user, "Tobi fixture", is_long_lived=True)
            print(json.dumps({
                "url": f"http://127.0.0.1:{web_port}",
                "audio": f"http://127.0.0.1:{audio_port}/episode.wav",
                "other": f"http://127.0.0.1:{audio_port}/other.wav",
                "token": token,
            }), flush=True)
            await asyncio.to_thread(sys.stdin.readline)
        finally:
            await mass.stop()
            await runner.cleanup()


async def check_handoff(server):
    from homeassistant.config_entries import ConfigEntry, ConfigEntryState
    from homeassistant.exceptions import ServiceValidationError
    from homeassistant.helpers import entity_registry as er
    from music_assistant_models.enums import MediaType, QueueOption

    from test_lifecycle import DOMAIN, IntegrationLifecycle

    fixture = IntegrationLifecycle("test_bookmark_isolated_across_setup_restart_and_removal")
    try:
        await fixture.asyncSetUp()
        hass = fixture.hass
        entry = ConfigEntry(
            domain="music_assistant", title="Music Assistant fixture",
            data={"url": server["url"], "token": server["token"]}, source="user",
            version=1, minor_version=1, options={}, discovery_keys=MappingProxyType({}),
            subentries_data=None, unique_id="tobi-live-test",
        )
        await hass.config_entries.async_add(entry)
        await hass.async_block_till_done()
        assert entry.state == ConfigEntryState.LOADED, (entry.state, entry.reason)
        client = entry.runtime_data.mass
        registry = er.async_get(hass)
        entity_id = registry.async_get_entity_id("media_player", "music_assistant", SPEAKER)
        assert entity_id, registry.entities

        flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"pairing_code": fixture.code}
        )
        assert result["type"] == "create_entry"
        await hass.async_block_till_done()

        # A pre-existing queue item is staged but left in place by the Tobi handoff.
        other = await client.music.get_item(MediaType.TRACK, server["other"], "builtin")
        await client.player_queues.play_media(SPEAKER, other, option=QueueOption.NEXT)
        old_item = (await client.player_queues.get_queue_items(SPEAKER))[0].queue_item_id

        headers = {"Authorization": f"Bearer {fixture.code}"}
        catalog_url = fixture.url.removesuffix("bookmark") + "catalog"
        async with ClientSession() as http:
            episodes = [
                {
                    "id": key, "show_id": SHOW_ID, "title": title,
                    "audio_url": url, "duration": 120, "published": 0,
                }
                for key, title, url in (
                    (OTHER_ID, "Other Tobi episode", server["other"]),
                    (EPISODE_ID, "Test episode", server["audio"]),
                )
            ]
            async with http.post(catalog_url, headers=headers, json={
                "shows": [{"id": SHOW_ID, "title": "Tobi fixture"}], "episodes": episodes,
            }) as response:
                assert response.status == 204, await response.text()

            async def phone_write(revision, position):
                async with http.post(fixture.url, headers=headers, json={
                    "base_revision": revision,
                    "operation_id": str(uuid4()),
                    "bookmark": {
                        "episode_id": EPISODE_ID, "title": "Test episode",
                        "position": position, "completed": False,
                    },
                }) as response:
                    assert response.status == 200, await response.text()
                    return await response.json()

            async def snapshot_until(condition):
                for _ in range(70):
                    async with http.get(fixture.url, headers=headers) as response:
                        data = await response.json()
                    if condition(data):
                        return data
                    await asyncio.sleep(0.1)
                raise AssertionError(data)

            await phone_write(0, 37)
            try:
                await hass.services.async_call(
                    DOMAIN, "resume_on_speaker", {"speaker": "media_player.invalid"}, blocking=True
                )
            except ServiceValidationError:
                pass
            else:
                raise AssertionError("An unrelated target was accepted")

            await hass.services.async_call(DOMAIN, "resume_on_speaker", {"speaker": entity_id}, blocking=True)
            queue = client.player_queues.get(SPEAKER)
            assert 37 <= queue.corrected_elapsed_time < 41, queue.corrected_elapsed_time
            assert queue.current_item.media_item.item_id == server["audio"]
            assert old_item in {item.queue_item_id for item in await client.player_queues.get_queue_items(SPEAKER)}
            initial = await snapshot_until(lambda data: data["revision"] > 1 and data["bookmark"]["position"] >= 37)
            await client.player_queues.seek(SPEAKER, 65)
            await client.player_queues.pause(SPEAKER)
            later = await snapshot_until(
                lambda data: data["revision"] > initial["revision"] and data["bookmark"]["position"] >= 65
            )

            rewind = await phone_write(later["revision"], 12)
            await client.player_queues.resume(SPEAKER)
            await asyncio.sleep(1.1)
            await client.player_queues.stop(SPEAKER)
            async with http.get(fixture.url, headers=headers) as response:
                assert await response.json() == rewind
    finally:
        await fixture.stop()
        fixture.directory.cleanup()


async def main():
    if "--serve-ma" in sys.argv:
        await serve_music_assistant()
        return
    env = {**os.environ, "PYTHONPATH": os.environ["TOBI_MA_SOURCE"], "PYTHONDEVMODE": "1"}
    process = await asyncio.create_subprocess_exec(
        os.environ["TOBI_MA_PYTHON"], __file__, "--serve-ma",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, env=env,
    )
    try:
        data = await asyncio.wait_for(process.stdout.readline(), timeout=30)
        await check_handoff(json.loads(data))
        print("Passed Home Assistant handoff using stock Music Assistant, seek, pause sync, and stale-write protection.")
    finally:
        if process.returncode is None:
            process.stdin.close()
            try:
                await asyncio.wait_for(process.wait(), timeout=15)
            except TimeoutError:
                process.terminate()
                await process.wait()
                raise


if __name__ == "__main__":
    asyncio.run(main())
