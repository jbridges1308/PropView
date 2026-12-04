# PropView for Mac

**Fly your FPV simulator inside your DJI goggles, from a Mac.** PropView streams your Mac's screen into DJI
FPV goggles over a USB cable: 1080p at up to 100 fps, with head tracking, and a lid-closed mode where the goggles
become the Mac's display.

**Free and open source.** Developer: **Jonathan Bridges**.

## Download

**[⬇ Download PropView 1.1 for Mac (.dmg)](../../releases/latest/download/PropView-1.1-mac.dmg)** · or the
[.zip](../../releases/latest/download/PropView-1.1-mac.zip) · all versions: [Releases](../../releases)

1. Open the .dmg and drag **PropView** into **Applications**, then open it.
2. The first time, macOS says it cannot check PropView for malware: PropView is free and not signed through
   Apple. Click **Done**, open **System Settings → Privacy & Security**, click **Open Anyway** next to PropView,
   and confirm. Only needed once.
3. PropView installs what it needs in a Terminal window (Homebrew, a few free tools, Apple's Command Line Tools)
   and builds its fast capture: a few minutes, once. When it says **Setup done**, open PropView again.
4. Plug in your goggles with a data cable, switch them on, and choose what to send. Allow **Screen Recording**
   for PropView when macOS asks.

With the .zip instead: unzip it and double-click **Start PropView.command** (same first-time steps).

Requirements: a Mac with Apple Silicon, macOS 13 or newer (tested on macOS 15.8, MacBook Pro), and an internet
connection for the first setup.

## Goggles

| Goggles | Status | Cable |
|---|---|---|
| **DJI Goggles 3** | Works, tested live (firmware 01.00.1500; the original project also runs 1300, 1400, 1600) | USB-C data cable |
| **DJI Goggles Integra / Goggles 2** | Built in, not yet tested live. Open More → DJI Virtual Flight on the goggles | USB-A to USB-C cable (USB-C to USB-C is not seen by the Mac) |
| DJI Goggles N3 | Not supported | |

## What it does

- **Low latency.** The screen is captured with Apple's ScreenCaptureKit and encoded by the Mac's hardware
  encoder in one small native helper. Measured on a MacBook Pro: about 12 ms on the Mac, about 3 ms over USB,
  about 8 ms (p95) until the goggles show the frame, plus the goggles' own panel. Steady 90-100 fps.
- **Goggles as display (lid closed).** PropView adds a virtual 1920×1080, 100 Hz monitor for the goggles, so the
  sim renders at exactly the goggles' resolution, and keeps the Mac awake with the lid closed while you fly (it
  asks for your password once to allow just that setting, and turns it back off when you stop).
- **My screen** mirrors your Mac's screen, with zoom; **Test pattern** checks the link without a sim.
- Head tracking is forwarded to opentrack (UDP 4242) for sims that use it.

## Safety and warranty

- **Goggles 3:** to receive video, the goggles are put into a temporary service mode. Powering them off and on
  undoes it; nothing is written to their system partition. Running extra code on the goggles may affect your DJI
  warranty or account: that risk is yours. Stop returns the goggles to their normal view.
- **Integra / Goggles 2** stay on their stock firmware; PropView uses their built-in Virtual Flight mode.
- Goggles use OLED panels: don't leave a still image up for a long time.
- Logs, if something goes wrong: `~/Library/Logs/Goggles/` (stream.log, app.log, helper.log).

## Credits and license

PropView is built on the work of others, with thanks:

- **[Shramko Goggles Link](https://github.com/AndriiShramko/shramko-goggles-link)** by Andrii Shramko and its
  contributors: the Goggles 3 receiver, protocol and streamer this app is based on. Its original README is in
  [docs/README-shramko-goggles-link.md](docs/README-shramko-goggles-link.md); its Mac port contributors are listed in
  [CONTRIBUTORS.md](CONTRIBUTORS.md).
- **[goggles-bridge](https://github.com/Ammaar-Alam/goggles-bridge)** by Ammaar Alam (GPL-3.0): Integra / Goggles 2
  support. It is downloaded during setup, not included here.
- Third-party components and their licenses: [THIRD_PARTY.md](THIRD_PARTY.md).

License: **AGPL-3.0-or-later** ([LICENSE](LICENSE)), the same as Shramko Goggles Link.

PropView is an independent, unofficial project. It is not made, endorsed, sponsored or supported by DJI. DJI, DJI
Goggles 3, Goggles Integra, Goggles 2 and Goggles N3 are trademarks of their owner, named only to say which
goggles it works with.

Release notes: [mac/RELEASE-1.1.md](mac/RELEASE-1.1.md).
