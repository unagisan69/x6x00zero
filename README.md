# x6x00zero

Radio companion for Xiegu X6100 and X6200 radios running
[OpenX6X00](https://github.com/Guru-RF/OpenX6X00). Derived from
[ICOMzero](https://github.com/unagisan69/ICOMzero/tree/c13e26ee853bbbcf9830f9cc8b9daa05fdfe6b98)
under GPL-3.0-only. Separate app, profiles, update channel and logbook.

![Home](docs/images/home.png) ![Live X6100 spectrum](docs/images/waterfall.png)

## Connect

1. Use a trusted local network. Enable TCI on the radio for audio and tuning
   and Remote for the spectrum. These WebSockets are unencrypted. Do not
   expose them to the public internet.
2. In Settings select X6100 or X6200. Set Host to the radio's name or IPv4
   address. Defaults are x6100.local, TCI control port 50001 and Remote port
   50002. Use the IP address if mDNS does not work. The firmware identifies
   itself as OpenX6X00, so the model label follows the selected profile.
3. Connect in Radio. On Cardputer use Enter to start or stop, Z/C to tune,
   B for bands, M for sideband, S for settings, Fn+F/X for zoom, Fn+S/D
   for volume, Fn+A for mute and Tab for help. The radio must allow TCI
   control for tuning. View-only sessions follow the radio's controls.
4. CW can change the radio mode and frequency. FT8 and FT4 use DIGU and
   designated band frequencies. Choose the band when prompted. Keep the
   device clock synchronized. Digital reception is silent. Tab opens the
   menu for maps, display settings and manual contacts.

## FT8 and FT4 contacts (experimental)

- Use only frequencies, power and modes authorized for your station. Verify
  the antenna or load, matching, power supply and duty cycle. Disable split,
  RIT and other transmitters. Close the radio's digital apps and unlock the dial.
  Enable TCI and Remote panel access. Keep the radio within reach.
- Enter your callsign, grid, TX level and power in Settings → Station
  (Cardputer digital menu → Settings). Check saved power before each session,
  including upgrades. New profiles start at 1 W. The maximum is the lower
  of 10 W and the radio's limit. Starting a call can change the radio's
  power setting, which persists. The measured output can overshoot before
  software can react. Choose a clear audio offset. Auto uses 1500 Hz for
  CQ and follows a selected signal for replies.
- Choose the band, then **Call CQ** or highlight a decode and choose
  **Call selected**. On Cardputer press Tab to see these commands.
  These actions can transmit repeatedly and sequence a contact. Monitor
  the exchange. Use **Stop TX** or Cardputer **Space** to cancel.
  With **Ask before TX** enabled, the radio may refuse the first request
  and display a prompt for 20 seconds. Verify the client name and IP,
  then select **Allow once** for this connection. Stay connected, wait
  for RX, clear the warning and start the call again. A timeout means
  the connection was denied. Reconnect before requesting permission again. No voice PTT, CW keying or tuner control.
- TX requires a verified clock, DIGU, power readback, live Remote meters
  and TCI audio pacing. Lost telemetry, excess power or SWR above 2 stops
  the exchange. Check the radio after any interruption. X6200 hardware
  remains unverified. Both modes have simulated audio round-trip tests.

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
