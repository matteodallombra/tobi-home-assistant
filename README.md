# Tobi Podcasts for Home Assistant

Tobi for iPhone can sync its latest podcast episode and playback position to Home Assistant. This preview syncs one playback bookmark, including completion status. You can inspect it with the **Get Tobi playback bookmark** action. The [Music Assistant source preview](MUSIC_ASSISTANT.md) shares playback bookmarks for a configured RSS feed. Queue sync and dashboard cards are planned.

## Install

Requires Home Assistant 2026.12.0 or later and a Tobi build with Home Assistant pairing in its Podcasts settings.

[![Add Tobi Podcasts to the Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=matteodallombra&repository=tobi-home-assistant&category=integration)

1. Back up your Home Assistant instance. Open **Settings → Marketplace → Add from link** and enter `https://github.com/matteodallombra/tobi-home-assistant`. Connect your GitHub account if Home Assistant prompts you.
2. Open **Tobi Podcasts**, choose a version, and select **Install**. Follow any restart prompt from Home Assistant.
3. On your iPhone, open **Tobi → Settings → Podcasts → Home Assistant**. Generate and copy the pairing code.
4. On the same iPhone, open Home Assistant as an administrator. Select **Settings → Devices & services → Add integration → Tobi Podcasts**, then paste the code. The code stays on the iPhone clipboard for five minutes.
5. In Tobi, enter your Home Assistant HTTPS address and tap **Connect**. Use your Home Assistant Cloud remote address to sync away from home.

The integration stores its bookmark in a dedicated Home Assistant storage file. The pairing code only authorizes the bookmark API. Home Assistant stores a hash of the code and Tobi stores the code in the iPhone Keychain.

## Verify the bookmark

1. Play a podcast in Tobi, then seek to a known time and pause. Check the status in **Tobi → Settings → Podcasts → Home Assistant**.
2. In Home Assistant, open **Developer Tools → Actions**, select **Get Tobi playback bookmark** (`readtako_podcasts.get_bookmark`), and run it. Check the episode title and position in seconds.
3. Repeat with Wi-Fi off to verify the Cloud connection. If you pause without a connection, open Tobi after the network is available and check that the pending update arrives.
4. **Resume on iPhone** in Tobi’s Home Assistant settings plays the synced position if that episode is present and playable in your local library.

## Remove the integration

Disconnect in Tobi. In **Settings → Devices & services**, delete the **Tobi Podcasts** entry. This revokes the pairing and removes its bookmark file. If you installed from the Marketplace, open the repository there and select **Uninstall**. If you installed manually, remove the integration directory and restart Home Assistant. If you need to recover from a startup failure, remove that specific folder using your established config access and restart, or restore the backup through Home Assistant’s recovery process.

## Local verification

With Home Assistant Core 2026.12.0 installed in an isolated Python environment, run `python tests/test_lifecycle.py` from the repository root. The test uses a disposable config directory and binds Home Assistant to loopback.
