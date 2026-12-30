# x6x00zero 0.4.17

- Remote now probes silent connections and waits for a timely response and fresh meter data before accepting commands. The two-second armed safety cutoff remains in place. Auto CQ stays stopped after a safety stop.
- On macOS and Linux, edit callsign and grid under Settings → Station. Callsign edits apply to the app. Clear a field to follow the radio again.
- On a paired X6100 with OpenX6X00 0.3.14 and the English 800×480 layout, save the grid to the radio from the desktop app. Exit FT8/FT4, disconnect the client and leave the radio on its home screen. Confirm the radio preview to save. The app then verifies the stored grid and callsign.
- The Cardputer keeps its compact interface and receives the Remote recovery improvements.

# x6x00zero 0.4.14

- On macOS and Linux, FT8 and FT4 now have a shorter waterfall, separate RX and TX markers, searchable band activity and hover tips. New decodes scroll into view without changing your manual selection.
- Selected Station follows the live exchange and shows grid, distance and bearing when available. Call CQ and Auto CQ sit side by side. Use Stop Auto CQ to end automatic calling.
- With QRZ enabled, x6x00zero queues new FT8 and FT4 contacts from this client's exchanges after matching the radio's log confirmation to a unique record. OpenX6X00 still handles Wavelog. Browsing the radio log does not upload past contacts.
- Use radio repeat timing and RF meter evidence to distinguish a late start from an early cutoff. Unverified short transmissions still trigger Stop. The latest short-TX diagnostic excludes callsigns and message text.

# x6x00zero 0.4.13

Add a rolling 24-hour worked-station filter for the current FT8 or FT4 band and mode. Preserve the previous Off and All time options. Refresh old provider history with Sync Log to include timestamps. Include dated QSOs from the radio log.

# x6x00zero 0.4.12 (local preview)

Use the highlighted live decode for manual contacts. Show the selected
station and wait for the radio to confirm its destination before following
new rows. An expired selection no longer disables the next valid call.

# x6x00zero 0.4.11

Confirm Hold Freq and the selected TX offset on the radio. Keep that offset during Auto CQ fallback calls.

# x6x00zero 0.4.10 (local preview)

Keep partial Remote frames buffered during temporary network stalls.
Continue checking Stop and the armed two-second meter cutoff while waiting. Include Linux TCP
counters in stale-meter reports. Show monitor-only recovery and direct
operators to the radio when Remote Stop is unavailable. Pause desktop TX
controls during ATU and display the original interlock reason.

# x6x00zero 0.4.9 (local preview)

Continue Auto CQ if the radio queues another 73 for the same logged
partner after a completed 73 or RR73. Preserve the listening window and
priority for new callers and repeated reports. Record unresolved queue
stops without saving callsigns or message text.

# x6x00zero 0.4.8 (local preview)

Probe Remote during Auto CQ meter gaps. Record frame age, worker timing
and probe response in last-auto-stop.json. Send Stop on the same tick
as the armed two-second meter cutoff.

# x6x00zero 0.4.7 (local preview)

Restore the FT8/FT4 display after an interrupted armed session. Check the
radio and use Clear warning once disarmed RX is confirmed. Auto CQ and
the tuner stay stopped. Save the last interruption in last-remote-disconnect.json.

# x6x00zero 0.4.6

Show the specific Auto CQ interlock and keep the latest guard failure
in last-auto-stop.json. In confirmed disarmed receive between rounds,
wait briefly for a fresh meter before selecting another transmission.
Armed sessions retain the two-second stale-meter cutoff.

# x6x00zero 0.4.5 (local preview)

Match resolved portable callers in native FT8 and FT4 messages, including
two-call replies without a grid. During the listening window, match a
pending radio reply to its recent decode before continuing. Show the
pending text when the destination cannot be verified. Check late FT8
starts against the radio countdown and RF meter. Report elapsed time
when a short transmission stops repeats.

# x6x00zero 0.4.4

Run the internal ATU on FT8 and FT4 entry and confirmed digital band
changes. Add manual tuning in digital modes and paired Radio/CW.
Cardputer Fn+A/S/D control the paired radio speaker.
Tuning transmits RF. Check the antenna and band before connecting.

# x6x00zero 0.4.3 (local preview)

Reconnect Remote after an idle receive disconnect. Cancel pending changes on
connection loss and never resume a transmission. Use the radio's digital
band keys and check each frequency change against the live panel.

# x6x00zero 0.4.2

Give direct callers priority over CQ repeats and calls to unanswered
fallback stations. Preserve an exchange once underway. Confirm the new
destination on the radio or request Stop. Honor Hold for direct replies.

# x6x00zero 0.4.1

Handle direct replies as soon as they arrive after the second CQ. Allow
a fresh repeated R-report to request another RR73 within the attempt limit.
Add manual Reply / continue, move Auto CQ beside Call CQ, resume following
at the bottom of the desktop list and notify on new firmware log events.
Read the OpenX6X00 radio log separately from device-local uploads. Label
configured power separately from the TX meter.

# x6x00zero 0.4.0 (local preview)

Read the radio's call and grid, follow its power setting, keep the waterfall
visible during TX and allow offset changes in receive. Refresh selected CQ
rows against the firmware reply history and allow calls when TX is enabled
but idle. Add supervised Auto CQ rounds for FT8 and FT4 with configurable
limits and a caller queue. The radio handles exchange timing and logging.
Auto CQ has only been tested with simulated radio events.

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
