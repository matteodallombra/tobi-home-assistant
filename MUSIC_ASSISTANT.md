# Tobi Podcasts in Music Assistant

Tobi is where you subscribe to shows and manage Up Next. The Music Assistant preview reads the catalog already shared with Home Assistant, including the ordered list of playable episodes. It uses the same episode identifiers for playback bookmarks in both directions. Add or remove a podcast in Tobi and reopen **Browse → Tobi Podcasts** after the phone syncs. Music Assistant's own player queue has its usual playback controls.

## Test the native Music Assistant source

1. Update the Home Assistant integration to Tobi Podcasts 0.2.0 and use a Tobi iPhone build with library sync. In Tobi, open **Settings → Podcasts → Home Assistant**, tap **Sync Now**, and check that it reports how many shows and episodes it shared.
2. Open a separate [Music Assistant DEV SERVER](https://contributors.music-assistant.io/providers/building-a-provider/#on-a-music-assistant-server). Use `matteodallombra/tobi-home-assistant@music-assistant-preview` in its **Provider repository** setting. If testing on the same host as regular Music Assistant, stop the regular server before starting DEV SERVER because their ports overlap.
3. Open the DEV SERVER's own web interface. In **Settings → Music Sources → Add a music source**, select **Tobi Podcasts**. Enter your Home Assistant HTTPS address and the Tobi pairing code. You can copy the code from Tobi's Home Assistant settings. If the source is missing in the DEV SERVER, check its startup log for the provider load result.
4. Open **Browse → Tobi Podcasts** and choose a show or **Up Next**. Choose a speaker and an episode. Check **Get Tobi playback bookmark** in Home Assistant and use **Sync Now → Resume on iPhone** to verify the return handoff.

Music Assistant's regular source list is controlled by its own community catalog. This provider is available from the development branch. On the normal Home Assistant installation, **Media → Tobi Podcasts** is also available for browsing the library and sending an episode URL to a compatible player. The Music Assistant provider handles bookmark sync during playback.

## Local regression test

Use the Music Assistant 2.10.15 source and dependencies in a disposable checkout, with this branch's `tobi_podcasts` provider copied into its `music_assistant/providers/` directory. Run `tests/test_music_assistant_provider.py` with `PYTHONDEVMODE=1` and `TOBI_HA_PYTHON` pointing to a separate Home Assistant Core 2026.11.3 Python environment. The test starts both servers on loopback. It verifies provider setup with the existing pairing, shared show and episode browsing, programmatic catalog edits, a seekable synthetic enclosure, and two-way bookmark sync.
