# Music Assistant provider preview

Tobi Podcasts is a Music Assistant music source. It uses Music Assistant's RSS support to browse and stream a podcast, and the Tobi Home Assistant integration to sync the latest playback bookmark in both directions. It takes one public RSS URL per source. Use the same feed in Tobi. Episode matching uses the RSS GUID, so feeds where the apps generate different IDs can still play but may have separate bookmarks.

This preview covers a single active listening session and the latest bookmark. Your Tobi subscription list, Up Next order, and queue edits are future work. Music Assistant can use its own queue to play episodes from the source.

## Test on isolated instances

1. Prepare a disposable Home Assistant instance with the `custom_components/readtako_podcasts` folder from this branch. Version 0.2.0b1 timestamps bookmark updates, which lets a newer rewind from Tobi take precedence over Music Assistant's older play history. The previous pairing and bookmark format are compatible with this version.
2. Pair Tobi with that test Home Assistant instance, or use a synthetic bookmark client. Tobi's Home Assistant settings can copy the scoped pairing code again after pairing.
3. Follow the [Music Assistant development server instructions](https://contributors.music-assistant.io/providers/building-a-provider/#on-a-music-assistant-server). Use `matteodallombra/tobi-home-assistant@music-assistant-preview` as the provider repository. Use an instance with its own storage and network ports.
4. In Music Assistant, choose **Settings → Music Sources → Add a music source → Tobi Podcasts**. Enter the podcast's RSS URL, the test Home Assistant HTTPS address, and the pairing code copied from Tobi. On a development server only, the provider also accepts loopback HTTP for automated tests.
5. Play an episode. The test Home Assistant instance's **Get Tobi playback bookmark** action shows the latest synced episode and position. On the iPhone, open **Tobi → Settings → Podcasts → Home Assistant**, tap **Sync Now**, then **Resume on iPhone**.

For local regression testing, use the Music Assistant 2.10.15 source and dependencies in a disposable checkout, with this branch's `tobi_podcasts` provider copied into its `music_assistant/providers/` directory. Run `tests/test_music_assistant_provider.py` in the Music Assistant environment with `PYTHONDEVMODE=1` and `TOBI_HA_PYTHON` pointing to a separate Home Assistant Core 2026.12.0 Python environment. The test starts both servers on loopback and serves a synthetic RSS episode. It verifies provider setup, browsing, a seekable enclosure, and bookmark sync in both directions including a backward seek.
