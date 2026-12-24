# Changelog

All notable changes to PETSKEY Remote. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/). The release workflow publishes each
version's section below as its release notes.

## [Unreleased]

### Changed

- **USB keyboard mode follows the TeensyROM's interface version 2.** The
  USB Keyboard Out registers moved from IO1 `$DE00`–`$DE03` to IO2
  `$DF0B`–`$DF0E`, clear of the SwiftLink, and lost their `"TRK"` ID bytes.
  The C64 program now finds them through the Multi IO descriptor at `$DF38`
  (`"TR"`, with bit 2 of `$DF3B` set) and writes there. When the keyboard runs
  beside a SwiftLink, it uses the keyboard and leaves the ACIA alone. Firmware
  with the first version's registers at `$DE00` is no longer recognized. Not
  yet tested on hardware.

## [0.2.0] - 2026-11-30

### Added

- **macOS host.** `netkbd_host.py` runs on a Mac too. It posts Quartz keyboard
  events (still standard library only), maps Alt to Option and Meta to Command,
  and repeats held keys itself (`--repeat-delay`, `--repeat-rate`). If it lacks
  the Accessibility permission, it stops and says how to grant it.
  `host/netkbd.plist` is a LaunchAgent that starts it at login, and
  `host/macos.map` makes C= the Command key. Both ship with releases.
- **USB keyboard mode.** With a TeensyROM firmware build that has the
  **USB Keyboard** Special IO, the TeensyROM itself is a USB keyboard for a PC,
  a Mac or a MiSTer, with no host program and no network. At start the C64
  program checks `$DE00` for the USB Keyboard registers, a SwiftLink, or
  neither, and says which it found. Over USB, a 6502 copy of the host's
  translator turns key codes into HID usages, so stock and custom keymaps work
  the same as over the network. Not yet tested on hardware. See
  [docs/USB-KEYBOARD.md](https://github.com/wesbiggs/petskey-remote/blob/main/docs/USB-KEYBOARD.md).
- `tools/hid_keytable.py` writes the Linux key code → HID usage table
  (`UsbKbdKeys.h`) for the TeensyROM firmware.
- **SHIFT three times switches C= between Alt and Super/Command.** Three SHIFT
  presses in a row, each within half a second of the last, switch it, and its
  legend on screen changes with it. This works over both the network and USB.
- `make test-6502` runs the C64 program's USB path in a 6502 emulator (py65)
  against the host's translator for every stock keymap. CI runs it.
- `make e2e` runs on macOS directly in a VICE window, with no Xvfb.

### Changed

- `pi/` is now `host/`, since the host program is no longer Pi-only.
- RESTORE now stays down for about 0.12 s (as long as it is lit on screen)
  instead of being released at once. Previously the computer could miss it.
- The README says "the Linux host" instead of "the Pi", and lists what you
  need and where to get a release.

## [0.1.0] - 2026-11-07

First release.

- The C64 program scans the keyboard matrix itself, including the C128's extra
  keys and CAPS LOCK. It dials a SwiftLink/TeensyROM Ethernet modem, sends each
  key's press and release along with its keymap, and draws the keyboard with
  every key's meaning. Pressed keys light up, and SHIFT shows the shifted
  legends. Settings (`PETSKEY.CFG`) and keymaps (`PETSKEY.K64`,
  `PETSKEY.K128`) are files on the disk.
- The Linux host (`netkbd_host.py`, standard library only) types the keys on
  a uinput virtual keyboard, using the C64's keymap. `--greeting` sets the
  line the C64 shows once connected.
- Unit tests, an end-to-end test in VICE against a mock TeensyROM modem, CI
  builds, and tagged releases.

[Unreleased]: https://github.com/wesbiggs/petskey-remote/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/wesbiggs/petskey-remote/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/wesbiggs/petskey-remote/releases/tag/v0.1.0
