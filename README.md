# Tobi Podcasts for Home Assistant

Tobi for iPhone shares its podcast library, Up Next order, and latest playback bookmark with Home Assistant. Shows and episodes with embedded HTTP credentials stay on the phone. The integration includes the Tobi app icon.

## Install or update

Requires Home Assistant 2026.11.3 or later and a Tobi build with Home Assistant pairing and library sync.

[![Add Tobi Podcasts to the Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=matteodallombra&repository=tobi-home-assistant&category=integration)

1. Back up your Home Assistant instance. In **Settings → Marketplace → Add from link**, enter `https://github.com/matteodallombra/tobi-home-assistant`. Connect GitHub if Home Assistant prompts you.
2. Install **Tobi Podcasts 0.2.0**. If you already installed Tobi, use **Settings → Updates** and follow Home Assistant's restart prompt. Version 0.1.x pairings and bookmarks carry over.
3. For a new pairing, generate the code in **Tobi → Settings → Podcasts → Home Assistant**. On the same iPhone, open Home Assistant, add the **Tobi Podcasts** integration under **Settings → Devices & services**, and paste the code. Return to Tobi, enter your Home Assistant HTTPS address, and tap **Connect**. Use your Home Assistant Cloud address for sync away from home.
4. In Tobi's Home Assistant settings, tap **Sync Now**. Once you see the shared show and episode counts, open **Media → Tobi Podcasts** in Home Assistant. Browse **Up Next** or pick a show. You can select a compatible player in the Home Assistant Media panel.

The Home Assistant Media panel sends the episode URL to the selected player. The native Music Assistant source adds playback bookmark sync. See the [Music Assistant preview](https://github.com/matteodallombra/tobi-home-assistant/blob/music-assistant-preview/MUSIC_ASSISTANT.md) for that setup.

## Verify or remove

Use **Developer Tools → Actions → Get Tobi playback bookmark** to inspect the latest position from Tobi. Tobi saves the pairing code in the iPhone Keychain, and Home Assistant stores its hash plus the library and bookmark in dedicated files. To remove the integration, disconnect in Tobi and delete **Tobi Podcasts** under **Settings → Devices & services**. Then uninstall it from Marketplace. That removes Tobi's data and revokes its pairing.

## Local verification

With Home Assistant Core 2026.11.3 installed in an isolated Python environment, run `python tests/test_lifecycle.py` from the repository root. The test uses a disposable config directory and binds Home Assistant to loopback.
