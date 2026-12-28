# x6x00zero 0.3.0

Cardputer, Linux and macOS use the onboard FT8 and FT4 apps through
OpenX6X00 Remote. Adds per-device pairing, native activity rows and
waterfall, radio CQ and reply commands, short-TX detection, and Remote
tuning for paired profiles. The radio can repeat after a network loss.
Check the radio itself for Stop confirmation. On OpenX6X00 v0.3.14, the X6100
completed one 5 W FT8 CQ after restart and re-pairing. The first attempt
had stopped at the radio's no-audio watchdog. FT4 TX remains untested.

# x6x00zero 0.2.2 (local preview)

Pace speaker and CW audio on a separate thread. Preserve FT8 and FT4
capture when delayed packets catch up promptly. Pause the client’s RX
audio subscription during digital TX and resume on release.

# x6x00zero 0.2.1

Identifies x6x00zero on the OpenX6X00 transmit prompt. Explains the
20-second approval window and distinguishes refused starts from an
interruption during audio. A refusal never schedules a retry.

# x6x00zero 0.2.0

Adds experimental FT8 and FT4 contacts on Cardputer, Linux and macOS.
Includes explicit CQ and reply controls, station power and level settings,
TCI audio pacing, Remote meter checks and stop controls. Voice and CW
remain receive only. Check existing station power before transmitting.

# x6x00zero 0.1.0

First receive-only release for OpenX6X00. Adds TCI audio and tuning, a separate
Remote spectrum feed and X6100/X6200 profiles to the ICOMzero user interface.
Includes CW, FT8 and FT4 decoding, reception maps and a private logbook.
