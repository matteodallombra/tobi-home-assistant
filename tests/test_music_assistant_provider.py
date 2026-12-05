"""Run Tobi on disposable Music Assistant 2.10.15 and Home Assistant 2026.11.3.

Run with Music Assistant on PYTHONPATH and the Tobi provider staged in its disposable
provider directory. Pass the isolated Home Assistant Python executable via TOBI_HA_PYTHON.
"""

import asyncio
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4
import wave

from aiohttp import ClientSession, web

BOOKMARK_PATH = "/api/readtako_podcasts/v1/bookmark"
CATALOG_PATH = "/api/readtako_podcasts/v1/catalog"
EPISODE_ID = sha256(b"tobi-provider-regression-episode").hexdigest()
NEXT_ID = sha256(b"tobi-provider-next-episode").hexdigest()
SHOW_ID = "b943edb8-bf69-4e64-8a30-eb9f1ea22483"



async def serve_home_assistant():
    from test_lifecycle import DOMAIN, IntegrationLifecycle

    fixture = IntegrationLifecycle("test_bookmark_isolated_across_setup_restart_and_removal")
    try:
        await fixture.asyncSetUp()
        flow = await fixture.hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        result = await fixture.hass.config_entries.flow.async_configure(
            flow["flow_id"], {"pairing_code": fixture.code}
        )
        assert result["type"] == "create_entry"
        await fixture.hass.async_block_till_done()
        print(json.dumps({"base": fixture.url.removesuffix(BOOKMARK_PATH), "code": fixture.code}), flush=True)
        await asyncio.to_thread(sys.stdin.readline)
    finally:
        await fixture.stop()
        fixture.directory.cleanup()


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


async def provider_check(ha):
    from music_assistant import MusicAssistant
    from music_assistant.controllers.discovery.controller import DiscoveryController
    from music_assistant_models.enums import FlowStepType, MediaType
    from music_assistant_models.errors import MediaNotFoundError
    from zeroconf.asyncio import AsyncZeroconf

    port = free_port()
    origin = f"http://127.0.0.1:{port}"
    audio = BytesIO()
    with wave.open(audio, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(120 * 8000 * 2))

    async def enclosure(request):
        return web.FileResponse(audio_path)

    async def no_discovery(self, config):
        self.config = config
        self._aiozc = AsyncZeroconf(interfaces=["127.0.0.1"])

    with TemporaryDirectory(prefix="tobi-real-ma-") as directory:
        root = Path(directory)
        audio_path = root / "audio.wav"
        audio_path.write_bytes(audio.getvalue())
        app = web.Application()
        app.router.add_get("/audio.wav", enclosure)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", port).start()

        core = {
            service: {"values": {"bind_ip": "127.0.0.1", "bind_port": free_port()}}
            for service in ("webserver", "streams")
        }
        (root / "settings.json").write_text(json.dumps({"core": core}))
        cache = root / "cache"
        cache.mkdir()
        mass = MusicAssistant(str(root), str(cache), safe_mode=True)
        try:
            with patch.object(DiscoveryController, "setup", no_discovery):
                await mass.start()
            flow = await mass.config.setup_provider("tobi_podcasts")
            assert flow.type == FlowStepType.FORM, flow
            assert {entry.key for entry in flow.entries} == {"home_assistant_url", "pairing_code"}
            setup_values = {
                "home_assistant_url": ha["base"],
                "pairing_code": ha["code"],
            }
            catalog = {
                "shows": [{"id": SHOW_ID, "title": "Tobi fixture"}],
                "episodes": [
                    {
                        "id": episode_id, "show_id": SHOW_ID, "title": title,
                        "audio_url": f"{origin}/audio.wav", "duration": 120, "published": date,
                    }
                    for episode_id, title, date in [(NEXT_ID, "Next in Tobi", 2), (EPISODE_ID, "Test episode", 1)]
                ],
            }
            async with ClientSession() as client:
                await phone_catalog(client, ha, catalog)
            result = await mass.config.submit_setup_flow(flow.flow_id, setup_values)
            assert result.type == FlowStepType.FINISH, result
            provider = mass.get_provider(result.result["instance_id"])
            assert provider is not None

            podcasts = [item async for item in provider.get_library_podcasts()]
            assert [item.name for item in podcasts] == ["Tobi fixture"]
            assert [item.name for item in await provider.browse(f"{provider.instance_id}://")] == [
                "Up Next", "Tobi fixture",
            ]
            episode = await provider.get_podcast_episode(EPISODE_ID)
            stream = await provider.get_stream_details(episode.item_id, MediaType.PODCAST_EPISODE)
            assert stream.path == f"{origin}/audio.wav" and stream.can_seek

            async with ClientSession() as client:
                async with client.get(stream.path, headers={"Range": "bytes=44-51"}) as response:
                    assert response.status == 206 and await response.read() == bytes(8)
                await verify_progress(mass, provider, episode, client, ha)
                path = f"{provider.instance_id}://up-next"
                assert [item.item_id for item in await provider.browse(path)] == [NEXT_ID, EPISODE_ID]
                second_show = {"id": str(uuid4()), "title": "New Tobi subscription"}
                await phone_catalog(client, ha, {
                    "shows": [*catalog["shows"], second_show],
                    "episodes": list(reversed(catalog["episodes"])),
                })
                await asyncio.sleep(2.1)
                assert [item.item_id for item in await provider.browse(path)] == [EPISODE_ID, NEXT_ID]
                assert [item.name async for item in provider.get_library_podcasts()] == [
                    "Tobi fixture", "New Tobi subscription",
                ]
                await phone_catalog(client, ha, {**catalog, "episodes": [catalog["episodes"][0]]})
                await asyncio.sleep(2.1)
                try:
                    await provider.get_stream_details(EPISODE_ID, MediaType.PODCAST_EPISODE)
                except MediaNotFoundError:
                    pass
                else:
                    raise AssertionError("Removed Tobi episode still playable")
        finally:
            await mass.stop()
            await runner.cleanup()


async def phone_catalog(client, ha, catalog):
    async with client.post(
        ha["base"] + CATALOG_PATH,
        headers={"Authorization": f"Bearer {ha['code']}"},
        json=catalog,
    ) as response:
        assert response.status == 204, await response.text()


async def verify_progress(mass, provider, episode, client, ha):
    headers = {"Authorization": f"Bearer {ha['code']}"}
    url = ha["base"] + BOOKMARK_PATH
    bookmark = {
        "episode_id": EPISODE_ID, "title": episode.name,
        "position": 38.5, "completed": False,
    }

    async def phone_write(revision, position):
        update = {
            "base_revision": revision, "operation_id": str(uuid4()),
            "bookmark": {**bookmark, "position": position},
        }
        async with client.post(url, headers=headers, json=update) as response:
            assert response.status == 200, await response.text()
            return await response.json()

    async def stored_position(position):
        for _ in range(50):
            async with client.get(url, headers=headers) as response:
                result = await response.json()
            if result["bookmark"]["position"] == position:
                return result
            await asyncio.sleep(0.04)
        raise AssertionError(f"Expected {position}, received {result['bookmark']['position']}")

    seed = await phone_write(0, 38.5)
    assert datetime.fromisoformat(seed["updated_at"]).tzinfo is not None
    assert await mass.music.get_resume_position(episode) == (False, 38500)

    await mass.music.mark_item_played(episode, fully_played=False, seconds_played=55, is_playing=True)
    checkpoint = await stored_position(55)
    await mass.music.mark_item_played(episode, fully_played=False, seconds_played=49)
    final = await stored_position(49)
    assert final["revision"] == checkpoint["revision"] + 1

    # A phone rewind beats the higher position Music Assistant already has in its playlog.
    rewind = await phone_write(final["revision"], 17)
    assert await mass.music.get_resume_position(episode) == (False, 17000)

    await mass.music.mark_item_played(episode, fully_played=False, seconds_played=21, is_playing=True)
    active = await stored_position(21)
    assert active["revision"] == rewind["revision"] + 1
    rewind = await phone_write(active["revision"], 11)
    # Send both old-player reports through the provider and wait for conflict handling.
    await provider.on_played(episode.media_type, EPISODE_ID, False, 23, episode, True)
    await provider.on_played(episode.media_type, EPISODE_ID, False, 24, episode, False)
    assert (await stored_position(11))["revision"] == rewind["revision"]


async def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--serve-ha":
        await serve_home_assistant()
        return
    process = await asyncio.create_subprocess_exec(
        os.environ["TOBI_HA_PYTHON"], __file__, "--serve-ha",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
    )
    try:
        address = await asyncio.wait_for(process.stdout.readline(), timeout=30)
        await provider_check(json.loads(address))
        print("Passed Music Assistant setup, catalog browsing, reordering, removal, and two-way Home Assistant bookmarks.")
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
