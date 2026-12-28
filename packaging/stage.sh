#!/bin/sh
set -eu
chmod 755 "$STAGE"
install -D -m 755 app/x6x00zero "$STAGE$APP_INSTALL_DIR/x6x00zero"
install -m 644 vendor/natural-earth/land.json "$STAGE$APP_INSTALL_DIR/land.json"
install -D -m 644 vendor/natural-earth/README.md "$STAGE/usr/share/doc/x6x00zero/natural-earth-README.md"
install -m 644 app/*.py app/radios.json "$STAGE$APP_INSTALL_DIR/"
install -m 644 vendor/us-states/states.sqlite3 "$STAGE$APP_INSTALL_DIR/states.sqlite3"
install -D -m 644 vendor/us-states/README.md "$STAGE/usr/share/doc/x6x00zero/us-states-README.md"
install -m 644 vendor/country-files/cty.dat "$STAGE$APP_INSTALL_DIR/cty.dat"
install -D -m 644 vendor/country-files/LICENSE "$STAGE/usr/share/doc/x6x00zero/country-files-LICENSE"
install -m 644 vendor/country-files/README.md "$STAGE/usr/share/doc/x6x00zero/country-files-README.md"
install -m 755 build/x6x00zero-ft8-decode build/x6x00zero-ft8-encode "$STAGE$APP_INSTALL_DIR/"
install -D -m 644 vendor/ft8_lib/LICENSE "$STAGE/usr/share/doc/x6x00zero/ft8_lib-LICENSE"
install -D -m 644 vendor/ft8_lib/fft/COPYING "$STAGE/usr/share/doc/x6x00zero/kissfft-COPYING"
install -D -m 644 vendor/ft8_lib/fft/LICENSES/BSD-3-Clause "$STAGE/usr/share/doc/x6x00zero/kissfft-LICENSE"
install -D -m 644 docs/meshcore-updater-LICENSE "$STAGE/usr/share/doc/x6x00zero/meshcore-updater-LICENSE"
install -D -m 644 LICENSE "$STAGE/usr/share/doc/x6x00zero/copyright"
install -D -m 644 CHANGELOG.md "$STAGE/usr/share/doc/x6x00zero/CHANGELOG.md"
install -d "$STAGE/usr/bin"
ln -s "$APP_INSTALL_DIR/x6x00zero" "$STAGE$INSTALL_PREFIX/bin/x6x00zero"
if [ "$INSTALL_PREFIX" != /usr ]; then
    ln -s "$APP_INSTALL_DIR/x6x00zero" "$STAGE/usr/bin/x6x00zero"
fi

# Optional administrator-approved Wi-Fi helper. No privilege rule is installed.
install -D -m 755 app/wifi_power.py "$STAGE/usr/lib/x6x00zero/wifi-power"
install -D -m 644 packaging/linux/x6x00zero-wifi-power.sudoers "$STAGE/usr/share/doc/x6x00zero/x6x00zero-wifi-power.sudoers"
