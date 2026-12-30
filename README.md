# x6x00zero

Radio companion for Xiegu X6100 and X6200 radios running
[OpenX6X00](https://github.com/Guru-RF/OpenX6X00). Derived from
[ICOMzero](https://github.com/unagisan69/ICOMzero/tree/c13e26ee853bbbcf9830f9cc8b9daa05fdfe6b98)
under GPL-3.0-only. Separate app, profiles, update channel and logbook.

![Home](docs/images/home.png) ![Live X6100 spectrum](docs/images/waterfall.png)

On macOS and Linux, use **Find** to search band activity and **Worked** to hide previous contacts on this band and mode. New decodes scroll into view. **Selected Station** follows the active exchange. The **Call** button names the station selected for a manual call. **Auto CQ** changes to **Stop Auto CQ** while active. The **•••** menu includes Record selected QSO and Clear warning.

## Connect

1. Enable Browser Remote on OpenX6X00. Use a trusted private network.
   Commands, pairing tokens and frames travel over unencrypted WebSockets.
   Enable TCI for listening in Radio and CW. FT8 and FT4 use Remote alone.
2. Choose the X6100 or X6200 profile in Settings and save the host and ports.
   Defaults are x6100.local, TCI 50001 and Remote 50002.
3. On Cardputer open Settings, select the radio and choose **Pair Remote**.
   On desktop disconnect and use Settings → Radio → **Pair Remote** with
   the active profile. Enter the six digits from the radio locally. Pair
   each device and hostname separately. To revoke access use the radio's
   browser sessions list. Keep remote-*.token in the app config private.
4. Open Radio for speaker playback, tuning and spectrum. Paired sessions can
   take control of the radio. Close the onboard digital app for normal tuning.
   Unpaired Radio retains legacy TCI tuning. Speaker audio buffers about
   0.9 seconds to smooth network delays. CW uses the radio's decoded text
   when available and has a local tone decoder.
5. Cardputer Radio uses Enter to connect, Z/C to tune, B for bands, M for
   sideband and Fn+F/X for zoom. In paired Radio, CW, FT8 and FT4,
   Fn+S/D change the radio speaker volume by one step. Fn+A mutes or
   restores its previous level within the session. Without Remote control,
   Radio/CW shortcuts adjust local playback instead.

## FT8 and FT4 contacts (experimental)

- **Opening FT8 or FT4 and changing digital bands can transmit RF.**
  Connect a suitable antenna or load and verify the band before opening.
  The internal ATU runs once on entry and after a confirmed band change.
  Idle reconnects and intermediate presets do not trigger tuning.
  On desktop use **Tune antenna (RF)** or **Tune ATU (RF)** for another
  cycle. On Cardputer use Tab → Tune antenna (RF) in digital modes or
  T in paired Radio/CW. Radio/CW band changes do not trigger tuning.
  Remote needs TX permission. The radio controls the tuning carrier power.
  Stop can cancel a pending press. Once tuning starts, monitor the radio
  directly. A return to receive does not confirm a match. Check SWR.
- Opening a digital session can open the onboard app, request control and
  switch its protocol or band. Keep the radio's clock synchronized. The
  radio runs the decoder, sequences contacts, generates tones and logs
  contacts. This app displays radio decodes and its audio waterfall.
  Selecting a TX offset enables Hold Freq on the radio. It stays enabled until
  you change it on the radio. Auto CQ respects Hold even when hunting other CQs.
  Cardputer uses W to toggle the waterfall and Tab for the menu.
- On a paired X6100 running OpenX6X00 0.3.14 with the English 800×480 layout,
  desktop **Settings → Station** can change the radio's QTH locator. Exit
  FT8/FT4, disconnect the desktop session and leave the radio on its home
  screen. Edit the four- or six-character grid and save. Leave the controls
  alone while Remote enters it. Confirm only if the preview matches. The
  app checks the saved grid and callsign through the radio's FT8 page.
  If interrupted, check the radio for an open editor and verify its saved
  locator before transmitting. Callsign edits apply only to this app.
  Clear a field and save to follow the radio again.
- Set your licensed call, grid, power, retries, Auto and Hold **on the radio**.
  Verify dial, antenna, TX offset, band permissions, time and station identity.
  The app reads the callsign and grid from the radio’s /ft8 page on connection
  and when opening settings. Reconnect after changing identity. Offline maps
  and logs may use previous local settings. TX uses the live radio power,
  up to the lower of the reported hardware maximum and 10 W.
  **Set** is the configured power. The TX meter shows measured output.
  OpenX6X00 v0.3.14 limits digital playback to 7 W and can apply a lower
  battery limit. The app never writes the power setting.
  Click the waterfall on desktop or use Z/C with the waterfall visible on
  Cardputer to move the offset in RX. During TX the last waterfall stays
  visible and frequency changes are ignored.
- Auto CQ recognizes resolved portable callers, including two-call replies
  without a grid. If the radio has a reply queued, the app checks the
  destination against a recent decode. When an Auto CQ safety check stops
  a round, the app displays the reason and saves the most recent failure
  in `last-auto-stop.json` in the local settings directory. The record
  includes radio status and timing, without callsigns or message text.
- **Auto CQ** requires Auto enabled on the radio and a readable identity.
  The defaults are two CQs, then up to five different stations in decreasing
  signal strength, two calls each. The app allows a receive period after
  the last attempt. A fresh direct caller takes priority over a pending
  CQ or an unanswered fallback call. Once a two-way exchange is underway,
  other callers wait in the queue. Only the most recent 48 firmware rows are addressable.
  CQ candidates expire after 90 seconds and up to 16 queued callers after
  120 seconds. After a contact or stalled exchange, callers take priority
  over a new round. Change limits and indefinite operation in digital settings.
  Set firmware retries at least as high as the desired attempts per stage
  (default four). Lower radio limits can end a stage earlier.
  Use **Stop Auto CQ** or the app’s Stop shortcut to cancel a session,
  including between rounds when the radio may already show TX off.
- Highlight a recent CQ or a message to your callsign, then click **Call**
  or **Reply** on desktop. The desktop shows the selected station and keeps
  the highlight until the radio confirms the destination. Selecting a row
  alone never starts TX. Choose a newer row if one expires.
- Use **Reply** (**Reply / continue** on Cardputer) on a recent message addressed to you to take
  over from Auto CQ in receive. This ends automatic rounds. If a station
  repeats its R-report in the receive window after your RR73, Auto CQ
  can answer again within the exchange-attempt limit.
- **Log** opens the radio's read-only /api/logs view. Switch to Local log
  for entries created on this device. Local uploads and exports stay
  separate. The radio handles its Wavelog submissions. A saved notification
  confirms a firmware log event, not acceptance by Wavelog.
- **Call CQ** and **Call selected** start the radio's own exchange. The
  firmware may repeat automatically, including after a disconnect. Supervise
  the radio. Use Space on Cardputer or Ctrl+Space on desktop to request Stop.
  Verify TX and CQ are off on the radio and press Stop there if needed.
  After a link loss during an armed exchange the display can reconnect
  in **Monitor only**. The app cannot stop the radio in this state.
  Press Stop on the radio, verify disarmed receive, then choose **Clear
  warning** to restore control. Start Auto CQ separately when ready.
  An early end, excess power, SWR over 2 or stale meters triggers a stop
  request during an app-initiated exchange. Network commands can be delayed.
  Never rely on the frontend as the only stop control.
- Cardputer and desktop use the radio's live row IDs for replies. Replayed
  history during initial connection is ignored. The app displays the radio's
  log confirmation. With QRZ enabled, check the Local log before recording a contact manually.
- An X6100 running OpenX6X00 v0.3.14 completed a single 5 W FT8 CQ on
  40 m and returned to RX. Its audio watchdog had interrupted an earlier
  attempt. After a restart, pair again if Remote rejects the saved session
  and check for live decodes before transmitting. An operator confirmed a complete FT8
  contact and Wavelog upload on macOS with 0.4.0. The 0.4.1 retry changes
  were tested in simulation. FT4 TX and X6200 hardware remain unverified.

Map uses PSK Reporter and local decodes. Online reports, updates and optional
QRZ/Wavelog sync need internet access. Log supports manual entry, ADIF import
and ADIF, ADX and CSV export. Settings and logs live under ~/.config/x6x00zero
on Linux or ~/Library/Application Support/x6x00zero on macOS. Keep these private.

## Install

Use the [release downloads](https://github.com/unagisan69/x6x00zero/releases).
Verify with SHA256SUMS. Cardputer Zero takes x6x00zero_*_arm64.deb (store code
X6ZR). For Debian desktops install x6x00zero-desktop for amd64 or arm64
(uConsole) with sudo apt install ./filename.deb. With optional administrator setup, Linux startup disables
Wi-Fi power saving when supported and saves that preference for active
NetworkManager connections. The package installs no sudo policy. An administrator may review and validate /usr/share/doc/x6x00zero/x6x00zero-wifi-power.sudoers with visudo -cf before installing it as /etc/sudoers.d/x6x00zero-wifi-power owned by root with mode 0440.
On Apple Silicon macOS 26+ open the DMG and drag x6x00zero into Applications.
This local build is ad-hoc signed and unnotarized. Gatekeeper may prompt.

## Development

Use Python 3 with NumPy, Pillow, websocket-client, paho-mqtt and Tk for desktop.
See packaging/meta.env for Cardputer dependencies, packaging/build-desktop.sh
for desktop dependencies and packaging/macos/requirements.txt for Mac.
Run make check test with a native C compiler. The Mac runner is tests/run_macos.py.
On Linux use make package-desktop or, on ARM64, make package APPBUILDER=/path/to/AppBuilder.
For macOS use Xcode 26+ and bash packaging/build-macos.sh in a prepared virtual environment.
Native decoder, FFT, geographic datasets and updater notices are included under
vendor and docs. Legacy protocol fixtures in tests are excluded from packages.

Live validation used an X6100 for audio, waterfall and FT8 reception.
X6200 compatibility uses the shared firmware protocol and awaits hardware testing.

## Worked-station filter

In **Settings → FT8 / FT4**, choose **Last 24 hours** under **Hide worked stations on this band and mode**. On Cardputer, open digital Settings and press Enter on **Hide worked band/mode** to cycle through **Off**, **Last 24 hours** and **All time**. Existing preferences carry over.

The rolling window matches the transmitting callsign, band and mode. A 20 m FT8 contact leaves that station visible on 40 m FT8 and 20 m FT4. Calls reappear 24 hours after the latest logged QSO, including across midnight. Direct calls to you, local TX and retained exchanges stay visible. Auto CQ skips filtered CQ targets while still answering direct callers.

Local logs are indexed automatically. Use **Sync Log** once to refresh older Wavelog or QRZ history with timestamps. Undated entries count only for **All time**.

The 24-hour filter also reads the paired radio’s OpenX6X00 log in the background. It uses dated QSOs, never the firmware’s undated worked flag. Browsing history does not upload contacts. With QRZ enabled and configured, a new
FT8 or FT4 save from an exchange operated by this client is matched against the radio log
by both callsigns, time, mode, band and dial. A unique match is copied locally for QRZ.
Unmatched receipts retry in the background. OpenX6X00 continues to handle Wavelog.
