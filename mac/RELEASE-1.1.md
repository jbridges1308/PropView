# PropView 1.1 for Mac

**PropView** puts your Mac screen in your goggles: it streams your Mac into DJI FPV goggles over USB, for flying FPV simulators in the goggles.

Developer: **Jonathan Bridges**  
Based on [Shramko Goggles Link](https://github.com/AndriiShramko/shramko-goggles-link) by Andrii Shramko and its
contributors, and on [goggles-bridge](https://github.com/Ammaar-Alam/goggles-bridge) by Ammaar Alam
(GPL-3.0) for Goggles Integra / Goggles 2. License: AGPL-3.0-or-later (see LICENSE and THIRD_PARTY.md).
Unofficial; not made or endorsed by DJI. DJI and the goggles' names are trademarks of their owner.

## Install and start

Download the .dmg, drag PropView into Applications and open it (or unzip the .zip and double-click **Start PropView.command**). The first run installs what it needs (Homebrew, a few tools,
Apple's Command Line Tools) and builds the low-latency helpers; later runs take a few seconds.

## What's in 1.1

Checked live on an Apple Silicon MacBook Pro, macOS 15.8, DJI Goggles 3 firmware 01.00.1500:

- **Low-latency capture**: native ScreenCaptureKit + Apple hardware encoder in one helper, no ffmpeg in
  between. Measured: about 12-16 ms on the Mac (capture to sent), about 3 ms over USB, send to the goggles'
  display about 8 ms (p95), plus the goggles' own panel (not measured). Steady ~90-100 fps.
- **Goggles as display (lid closed)**: a virtual 1920x1080, 100 Hz "DJI Goggles" monitor for the sim, with
  lid-close sleep switched off while flying and back on at Stop (one password prompt, once). About 16 minutes
  flown with the lid closed at ~90 fps.
- Stable 100 fps (no more 100 -> 50 fps switching with the native capture), start again after Stop without
  rebooting the goggles, clear messages for missing permissions, setup or cables.
- Timing in the log: Mac capture -> sent, encoder time, USB and goggles times.

Built in, **not yet tested live**:

- **Goggles Integra / Goggles 2** through goggles-bridge (stock firmware, DJI Virtual Flight mode). Needs a
  USB-A to USB-C cable (a USB-C to USB-C cable is not seen by the Mac).

## Notes

- DJI Goggles 3 are put in a temporary service mode, undone by powering them off and on. Nothing is written to
  their system partition, but this may affect your DJI warranty. Integra / Goggles 2 stay on stock firmware.
- Logs: ~/Library/Logs/Goggles/ (stream.log, app.log, helper.log).
