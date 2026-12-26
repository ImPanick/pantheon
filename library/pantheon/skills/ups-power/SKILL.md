---
name: ups-power
description: Read a UPS through NUT or apcupsd, say what its numbers mean and when to act, and shut machines down in the right order.
version: 1.0.0
category: gear
tags: [ups, nut, apcupsd, power, battery, outage, shutdown]
fits: [ups, nut, network ups tools, apcupsd, upsd, apc ups, smart ups, back ups pro, eaton ups, cyberpower ups]
requires_toolsets: [host]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

A UPS watched by NUT 2.8 or apcupsd 3.14 on a machine Pantheon has access to.

## Procedure

1. **Look:** `diagnose ups` on the machine the UPS is plugged into. It asks apcupsd, or every UPS that NUT knows. Then `diagnose service nut-monitor` or `diagnose service apcupsd`: with it stopped, nothing shuts down in an outage. `diagnose log_search battery` shows past outages.
2. **State:** NUT `ups.status` is a row of words: `OL` on mains, `OB` on battery, `LB` battery low, `RB` replace battery, `CHRG` charging, `OVER` overloaded, `BYPASS` no battery protection, `OFF` feeds nothing, `CAL` calibrating, `FSD` shutdown has been ordered. `TRIM` and `BOOST` mean the mains is off its voltage and the UPS corrects it. apcupsd `STATUS` says ONLINE, ONBATT, LOWBATT, REPLACEBATT, OVERLOAD or COMMLOST.
3. **Numbers:** charge in percent is `battery.charge` or `BCHARGE`. **Time left is `battery.runtime` in seconds in NUT, `TIMELEFT` in minutes in apcupsd.** Load in percent is `ups.load` or `LOADPCT`. Last battery change: `battery.date` or `BATTDATE`. Last test: `ups.test.result` or `SELFTEST`. Not every UPS reports each one.
4. **When it acts alone:** NUT shuts down at `OB` with `LB`; the UPS sets `LB` at `battery.charge.low` or `battery.runtime.low`. apcupsd shuts down at the first of `MBATTCHG` percent (5 unless set), `MINTIMEL` minutes (3 unless set) or `MAXTIME` seconds where that is set.
5. **When to speak up:** at once for `OB`, `LB`, `OVER`, `BYPASS`, `OFF` or lost contact. This week for `RB`. Compare the time left with how long the machines really need to stop: with guests or databases, a few minutes is often too little.
6. **Order of a clean shutdown:** what uses storage first (guests, containers, applications), then the hosts, then storage, then the network gear, and last the machine that holds the UPS cable. In NUT that machine is the `primary`; the others are `secondary`, and must be down before it cuts the power.

## Pitfalls

- **Never run `upsmon -c fsd` to try something.** It really shuts down every machine on that UPS, and can not be called back.
- The primary waits only `HOSTSYNC` seconds, 15 unless set, for the others. A slow one loses power while still writing.
- After an `FSD`, NUT keeps it until its server restarts.
- Do not switch off a UPS, start a battery test or a calibration from here: with a weak battery it drops the load.
- Time left is the UPS's own guess, at the load of this moment.

## Verification

- `diagnose ups` says `OL` or ONLINE, no `RB`, charge near 100 and a time left longer than the shutdown takes.

## Reference

Checked against NUT 2.8.5 and apcupsd 3.14.14, https://github.com/networkupstools/nut/blob/v2.8.5/docs/new-drivers.txt, https://github.com/networkupstools/nut/blob/v2.8.5/docs/nut-names.txt, https://github.com/networkupstools/nut/blob/v2.8.5/docs/man/upsmon.txt, https://github.com/networkupstools/nut/blob/v2.8.5/docs/man/upsmon.conf.txt, https://manpages.debian.org/trixie/apcupsd/apcaccess.8.en.html, https://manpages.debian.org/bookworm/apcupsd/apcupsd.conf.5.en.html, 2026-12-26.
