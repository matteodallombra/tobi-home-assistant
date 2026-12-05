# Tobi Podcasts for Home Assistant

Tobi for iPhone shares its podcast library, Up Next order, and latest playback bookmark with Home Assistant. Shows and episodes with embedded HTTP credentials stay on the phone.

## Install or update

Requires Home Assistant 2026.11.3 or later and a Tobi build with Home Assistant pairing and library sync.

[![Add Tobi Podcasts to the Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=matteodallombra&repository=tobi-home-assistant&category=integration)

1. Back up your Home Assistant instance. In **Settings → Marketplace → Add from link**, enter `https://github.com/matteodallombra/tobi-home-assistant`. Connect GitHub if Home Assistant prompts you.
2. Install **Tobi Podcasts 0.2.2**. If you already installed Tobi, use **Settings → Updates** and follow Home Assistant's restart prompt. Existing pairings, catalogs, and bookmarks carry over.
3. For a new pairing, generate the code in **Tobi → Settings → Podcasts → Home Assistant**. On the same iPhone, open Home Assistant, add the **Tobi Podcasts** integration under **Settings → Devices & services**, and paste the code. Return to Tobi, enter your Home Assistant HTTPS address, and tap **Connect**. Use your Home Assistant Cloud address for sync away from home.
4. In Tobi's Home Assistant settings, tap **Sync Now**. Once you see the shared show and episode counts, open **Media → Tobi Podcasts** in Home Assistant. Browse **Up Next** or pick a show. You can select a compatible player in the Home Assistant Media panel.

## Resume on Sonos

Use **Developer Tools → Actions → Resume Tobi on Sonos** and select a speaker connected through Home Assistant's Sonos integration. The action starts the shared episode and seeks to the bookmark once the speaker reports playback. Pause on the speaker, then use **Sync Now → Resume on iPhone** in Tobi to return to the phone. The action is `readtako_podcasts.resume_on_sonos` in automations.

Opening an episode directly from **Media → Tobi Podcasts** plays it from the beginning. Use the resume action to share progress with Tobi.

To play the first episode in Up Next when a physical button is pressed, create a Home Assistant automation with your button's press as the trigger. Add **Resume Tobi on Sonos**, select the speaker, and turn on **Start with first Up Next episode**. The action reads Tobi's latest synced order each time. If the saved bookmark is for a different episode, the first episode starts at the beginning.

## Resume on Music Assistant

Use your existing Music Assistant server and the built-in [Home Assistant Music Assistant integration](https://www.home-assistant.io/integrations/music_assistant/). The speaker you want to use should show up as a Music Assistant media player in Home Assistant.

1. In Tobi, tap **Sync Now** to share the latest position with Home Assistant.
2. In Home Assistant, open **Developer Tools → Actions → Resume Tobi on Music Assistant**, select a Music Assistant speaker, and run the action. It starts at the saved position or plays the first shared episode in Up Next if there is no resumable bookmark. The remaining items in the speaker's queue stay in place. You can use the same action in an automation as `readtako_podcasts.resume_on_speaker`.
3. Pause in Music Assistant when you want to move back to the iPhone. In Tobi, open **Settings → Podcasts → Home Assistant**, tap **Sync Now**, then **Resume on iPhone**.

The action syncs the episode it starts. Direct playback from **Media → Tobi Podcasts** plays the episode URL. Manage the shared Up Next list in Tobi. For native browsing inside Music Assistant, see the [development preview](https://github.com/matteodallombra/tobi-home-assistant/blob/music-assistant-preview/MUSIC_ASSISTANT.md).

## Verify or remove

Use **Developer Tools → Actions → Get Tobi playback bookmark** to inspect the latest position from Tobi. Tobi saves the pairing code in the iPhone Keychain, and Home Assistant stores its hash plus the library and bookmark in dedicated files. To remove the integration, disconnect in Tobi and delete **Tobi Podcasts** under **Settings → Devices & services**. Then uninstall it from Marketplace. That removes Tobi's data and revokes its pairing.

## Local verification

With Home Assistant Core 2026.11.3 installed in an isolated Python environment, run `python tests/test_lifecycle.py` from this checkout. The test uses a disposable config directory and binds Home Assistant to loopback.

For the speaker handoff regression, also install Home Assistant's Music Assistant client requirement in that environment. Set `TOBI_MA_SOURCE` and `TOBI_MA_PYTHON` to a disposable Music Assistant 2.10.15 source checkout and its Python interpreter, then run `python tests/test_live_music_assistant.py`. This starts a loopback Music Assistant server with a virtual speaker and synthetic audio. Install FFmpeg for the fixture server.
