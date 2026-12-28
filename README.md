# x6x00zero

Radio companion for Xiegu X6100 and X6200 radios running
[OpenX6X00](https://github.com/Guru-RF/OpenX6X00). Derived from
[ICOMzero](https://github.com/unagisan69/ICOMzero/tree/c13e26ee853bbbcf9830f9cc8b9daa05fdfe6b98)
under GPL-3.0-only. Separate app, profiles, update channel and logbook.

![Home](docs/images/home.png) ![Live X6100 spectrum](docs/images/waterfall.png)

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
   sideband, Fn+F/X for zoom, Fn+S/D for volume and Fn+A for mute.

## FT8 and FT4 contacts (experimental)

- Opening a digital session can open the onboard app, request control and
  switch its protocol or band. Keep the radio's clock synchronized. The
  radio runs the decoder, sequences contacts, generates tones and logs
  contacts. This app displays radio decodes and its audio waterfall.
  Cardputer uses W to toggle the waterfall and Tab for the menu.
- Set your licensed call, grid, power, retries, Auto and Hold **on the radio**.
  Verify dial, antenna, TX offset, band permissions, time and station identity.
  Local callsign and grid are for maps and logs. The saved app power limit
  blocks starts above that setting (default 1 W). Auto offset leaves the
  radio's offset unchanged. An explicit offset changes the radio setting.
- **Call CQ** and **Call selected** start the radio's own exchange. The
  firmware may repeat automatically, including after a disconnect. Supervise
  the radio. Use Space on Cardputer or Ctrl+Space on desktop to request Stop.
  Verify TX and CQ are off on the radio and press Stop there if needed.
  An early end, excess power, SWR over 2 or stale meters triggers a stop
  request during an app-initiated exchange. Network commands can be delayed.
  Never rely on the frontend as the only stop control.
- Cardputer and desktop use the radio's live row IDs for replies. Replayed
  history during initial connection is ignored. The app displays the radio's
  log confirmation. Use Record QSO for a separate local record.
- An X6100 running OpenX6X00 v0.3.14 completed a single 5 W FT8 CQ on
  40 m and returned to RX. Its audio watchdog had interrupted an earlier
  attempt. After a restart, pair again if Remote rejects the saved session
  and check for live decodes before transmitting. Independent reception,
  a full contact, FT4 TX and X6200 hardware remain unverified.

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
