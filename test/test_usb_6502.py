#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The C64 program's USB path, run in a 6502 emulator (py65) against the real build.

  make test-6502          (after `make`; needs `pip install py65`)

The 6502 translator must hold down the same keys as netkbd_host.py's Translator for
the same byte stream: both are fed random key sequences through every stock keymap,
and after every byte the HID usages a model of the TeensyROM's "USB Keyboard" Special
IO holds are compared with the Linux keys the Translator holds, mapped to usages. The
start-up detection is checked too: the USB registers, a SwiftLink, and nothing there.
"""
import os
import random
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'host'))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import netkbd_host as host  # noqa: E402
import hid_keytable  # noqa: E402

try:
    from py65.devices.mpu6502 import MPU
    from py65.memory import ObservableMemory
except ImportError:  # pragma: no cover
    MPU = None

PRG = os.path.join(ROOT, 'build', 'petskey-remote.prg')
LABELS = os.path.join(ROOT, 'build', 'labels')
IO1 = 0xDE00
IO2 = 0xDF00
KBD = 0xDF0B                 # USB Keyboard Out, interface version 2
DESC = 0xDF38                # Multi IO's descriptor: "TR", Mask1, Mask2, Cfg1, Cfg2
MIO_KBDOUT = 0x04            # USB Keyboard Out's bit in Mask2
TRAMPOLINE = 0x02A7          # free in the C64's page 2
STEP_LIMIT = 200000
TICK_CYCLES = 8400           # one keyboard scan: a byte must be handled well inside it
HID = hid_keytable.build_table()


def labels():
    out = {}
    with open(LABELS) as f:
        for line in f:
            parts = line.split()
            if len(parts) == 3 and parts[0] == 'al':
                out[parts[2].lstrip('.')] = int(parts[1].split(':')[1], 16)
    return out


class UsbKeyboard:
    """The registers as docs/USB-KEYBOARD.md describes them: four at $DF0B, and the
    Multi IO descriptor at $DF38 with USB Keyboard Out in its set (mask2). All else in
    IO1 and IO2 is open bus."""

    def __init__(self, host_present=True, mask2=MIO_KBDOUT):
        self.counts = {}
        self.status = 1 if host_present else 0
        self.mask2 = mask2
        self.writes = []

    def held(self):
        return {u for u, n in self.counts.items() if n}

    def write(self, addr, value):
        reg = addr - KBD
        self.writes.append((reg, value))
        valid = value and (value <= 0x7F or 0xE0 <= value <= 0xE7)
        if reg == 0 and valid:
            self.counts[value] = self.counts.get(value, 0) + 1
        elif reg == 1 and valid and self.counts.get(value):
            self.counts[value] -= 1
        elif reg == 2:
            self.counts.clear()

    def read(self, addr):
        if KBD <= addr < KBD + 4:
            return [self.status, 0, 2, 0][addr - KBD]
        if DESC <= addr < DESC + 6:
            return [ord('T'), ord('R'), 0, self.mask2, 0, 0][addr - DESC]
        return 0xFF


class Acia:
    def __init__(self):
        self.regs = [0, 0x10, 0, 0]
        self.writes = []

    def write(self, addr, value):
        self.writes.append((addr - IO1, value))
        if addr - IO1 in (2, 3):
            self.regs[addr - IO1] = value

    def read(self, addr):
        reg = addr - IO1
        return self.regs[reg] if 0 <= reg < 4 else 0xFF


class Both:
    """Multi IO with SwiftLink and USB Keyboard Out side by side."""

    def __init__(self, mask2=MIO_KBDOUT):
        self.acia, self.kbd = Acia(), UsbKeyboard(mask2=mask2)

    def write(self, addr, value):
        (self.acia if addr < IO2 else self.kbd).write(addr, value)

    def read(self, addr):
        return (self.acia if addr < IO2 else self.kbd).read(addr)


class OpenBus:
    def __init__(self):
        self.writes = []

    def write(self, addr, value):
        self.writes.append((addr - IO1, value))

    def read(self, addr):
        return 0xFF


@unittest.skipUnless(MPU, 'needs py65 (pip install py65)')
@unittest.skipUnless(os.path.exists(PRG), 'needs the build (make)')
class Usb6502Test(unittest.TestCase):
    def machine(self, device):
        mem = ObservableMemory()
        with open(PRG, 'rb') as f:
            data = f.read()
        load = data[0] | data[1] << 8
        for i, b in enumerate(data[2:]):
            mem[load + i] = b
        mem[0xFFD2] = 0x60                     # CHROUT: RTS
        mem.subscribe_to_write(range(IO1, IO2 + 0x100), device.write)
        mem.subscribe_to_read(range(IO1, IO2 + 0x100), device.read)
        mpu = MPU(memory=mem)
        return mem, mpu

    def call(self, mem, mpu, addr, a=0):
        mem[TRAMPOLINE:TRAMPOLINE + 3] = [0x20, addr & 0xFF, addr >> 8]
        mpu.pc, mpu.a, mpu.sp = TRAMPOLINE, a, 0xFF
        start = mpu.processorCycles
        for _ in range(STEP_LIMIT):
            if mpu.pc == TRAMPOLINE + 3:
                return mpu.processorCycles - start
            mpu.step()
        self.fail(f'no return from ${addr:04x}')

    def setUp(self):
        self.lab = labels()

    def start(self, keymap):
        dev = UsbKeyboard()
        mem, mpu = self.machine(dev)
        mem[self.lab['usb']] = 1
        data = b'PKM\x01' + host.encode_map(keymap)
        for i, b in enumerate(data):
            mem[self.lab['keys_buf'] + i] = b
        self.call(mem, mpu, self.lab['usb_begin'])
        return dev, mem, mpu

    def reference(self, keymap):
        held = set()

        def emit(key, value):
            (held.add if value else held.discard)(key)
        return host.Translator(keymap, emit), held

    def keymaps(self):
        for machine in ('c64', 'c128'):
            for layout in ('symbolic', 'positional'):
                yield f'{machine} {layout}', machine, host.build_keymap(machine, layout)
            yield f'{machine} macos', machine, host.build_keymap(
                machine, 'symbolic', [os.path.join(ROOT, 'host', 'macos.map')])

    def test_matches_the_host_translator(self):
        rng = random.Random(6526)
        for name, machine, keymap in self.keymaps():
            codes = list(range(64)) + (list(range(64, 88)) if machine == 'c128' else [])
            for run in range(12):
                dev, mem, mpu = self.start(keymap)
                ref, ref_held = self.reference(keymap)
                down, caps = set(), False
                for step in range(150):
                    r = rng.random()
                    if r < 0.03:
                        stream = [0xFE]                          # heartbeat
                    elif r < 0.05:
                        stream = [0x58, 0xD8]                  # RESTORE: down + up
                    elif r < 0.07 and machine == 'c128':
                        caps = not caps
                        stream = [0x59 if caps else 0xD9]
                    elif r < 0.08:
                        stream, down = [0xFC], set()          # bye: release everything
                    elif r < 0.10:
                        stream = [rng.choice(codes) | 0x80]   # up of a key held before the scan
                    else:
                        code = rng.choice(sorted(down) if len(down) >= 4 else codes)
                        stream = [code | 0x80] if code in down else [code]
                        (down.discard if code in down else down.add)(code)
                    for b in stream:
                        cycles = self.call(mem, mpu, self.lab['usb_feed'], b)
                        self.assertLess(cycles, TICK_CYCLES // 2, (name, b))
                        if b == 0xFC:
                            ref.release_all()
                        elif b < 0x80:
                            ref.key_down(b)
                        elif b < 0xE0:
                            ref.key_up(b & 0x7F)
                        want = {HID[k] for k in ref_held if HID[k]}
                        self.assertEqual(dev.held(), want,
                                         f'{name}, run {run}, step {step}, byte ${b:02x}')

    def test_shift_overrides(self):
        keymap = host.build_keymap('c64', 'symbolic')
        dev, mem, mpu = self.start(keymap)
        C = host.C64_CODES
        feed = lambda b: self.call(mem, mpu, self.lab['usb_feed'], b)
        feed(C['LSHIFT'])
        self.assertEqual(dev.held(), {0xE1})
        feed(C['2'])                                   # SHIFT+2 = SHIFT+APOSTROPHE
        self.assertEqual(dev.held(), {0xE1, 0x34})
        feed(C['2'] | 0x80)
        feed(C['7'])                                   # SHIFT+7 = APOSTROPHE, SHIFT let go
        self.assertEqual(dev.held(), {0x34})
        feed(C['7'] | 0x80)
        self.assertEqual(dev.held(), {0xE1})
        feed(C['LSHIFT'] | 0x80)
        self.assertEqual(dev.held(), set())
        feed(0xFE)
        self.assertIn((3, 0xFE), dev.writes)

    def test_shift_three_times_switches_commodore(self):
        C = host.C64_CODES
        SHIFT, CBM, A = C['LSHIFT'], C['COMMODORE'], C['A']
        usage = {host.LINUX_KEYS['LEFTALT']: 0xE2, host.LINUX_KEYS['LEFTMETA']: 0xE3}
        for machine in ('c64', 'c128'):
            keymap = host.build_keymap(machine, 'symbolic')
            dev, mem, mpu = self.start(keymap)
            lab = self.lab

            def out(b):                               # a byte leaving the queue
                self.call(mem, mpu, lab['watch_taps'], b)
                self.assertEqual(mpu.a, b, 'watch_taps keeps A')
                self.call(mem, mpu, lab['usb_feed'], b)

            def tick(n):
                for _ in range(n):
                    mem[lab['cbm_redraw']] = 0        # no screen here to draw on
                    self.call(mem, mpu, lab['tick_cbm'])

            def tap(code, ticks=5):
                out(code)
                tick(ticks)
                out(code | 0x80)
                tick(ticks)

            def cbm_sends():
                n = len(dev.writes)
                tap(CBM)
                return [w for w in dev.writes[n:] if w[0] != 3]

            first = usage[keymap['plain'][CBM][1]]
            second = {0xE2: 0xE3, 0xE3: 0xE2}[first]  # the other of Alt and GUI
            self.assertEqual(cbm_sends(), [(0, first), (1, first)], machine)
            tap(SHIFT)
            tap(SHIFT)
            self.assertEqual(cbm_sends(), [(0, first), (1, first)], f'{machine}: two presses')
            tap(SHIFT)
            tap(SHIFT)
            tap(SHIFT)
            self.assertEqual(cbm_sends(), [(0, second), (1, second)], f'{machine}: three')
            self.assertEqual(mem[lab['map_dirty']], 1, 'the network host gets the new map')
            tap(SHIFT)
            tap(SHIFT)
            tap(A)
            tap(SHIFT)
            self.assertEqual(cbm_sends(), [(0, second), (1, second)], f'{machine}: broken row')
            for _ in range(3):
                tap(SHIFT, 40)
            self.assertEqual(cbm_sends(), [(0, second), (1, second)], f'{machine}: too slow')
            n = len(dev.writes)
            out(CBM)                                  # held through the switch back
            for _ in range(3):
                tap(SHIFT)
            out(CBM | 0x80)
            self.assertEqual([w for w in dev.writes[n:] if w[1] != 0xE1 and w[0] != 3],
                             [(0, second), (1, second)], f'{machine}: released as pressed')
            self.assertEqual(cbm_sends(), [(0, first), (1, first)], f'{machine}: switched back')

    def test_switched_keymap_goes_to_the_network_host(self):
        dev = Acia()
        mem, mpu = self.machine(dev)
        keymap = host.build_keymap('c64', 'symbolic')
        for i, b in enumerate(b'PKM\x01' + host.encode_map(keymap)):
            mem[self.lab['keys_buf'] + i] = b
        shift = host.C64_CODES['LSHIFT']
        for _ in range(3):
            self.call(mem, mpu, self.lab['watch_taps'], shift)
        self.call(mem, mpu, self.lab['send_map'])
        sent = bytes(v for reg, v in dev.writes if reg == 0)
        self.assertEqual(sent[0], 0xF1)
        size = sent[1] | sent[2] << 8
        cbm = host.C64_CODES['COMMODORE']
        self.assertEqual(host.decode_map(sent[3:3 + size])['plain'][cbm][1],
                         host.LINUX_KEYS['LEFTMETA'])
        self.assertEqual(keymap['plain'][cbm][1], host.LINUX_KEYS['LEFTALT'])

    def test_detects_the_usb_registers_and_leaves_them_alone(self):
        dev = UsbKeyboard()
        mem, mpu = self.machine(dev)
        self.call(mem, mpu, self.lab['detect_io'])
        self.assertFalse(mpu.p & 1)
        self.assertEqual(mem[self.lab['usb']], 1)
        self.assertEqual(dev.writes, [])               # no ACIA set-up written over them
        self.call(mem, mpu, self.lab['rx_off'])
        self.call(mem, mpu, self.lab['rx_on'])
        self.assertEqual(dev.writes, [])

    def test_old_usb_registers_are_not_taken_for_new_ones(self):
        # interface version 1 ("TRK" at $DE04) is no longer looked for
        class OldUsb(OpenBus):
            def read(self, addr):
                return {0xDE04: ord('T'), 0xDE05: ord('R'), 0xDE06: ord('K')}.get(addr, 0xFF)
        mem, mpu = self.machine(OldUsb())
        self.call(mem, mpu, self.lab['detect_io'])
        self.assertTrue(mpu.p & 1)
        self.assertEqual(mem[self.lab['usb']], 0)

    def test_usb_beside_a_swiftlink_uses_usb(self):
        dev = Both()
        mem, mpu = self.machine(dev)
        self.call(mem, mpu, self.lab['detect_io'])
        self.assertFalse(mpu.p & 1)
        self.assertEqual(mem[self.lab['usb']], 1)
        self.assertEqual(dev.acia.writes, [])          # the ACIA is left alone
        self.assertEqual(dev.kbd.writes, [])

    def test_multi_io_without_the_keyboard_uses_the_swiftlink(self):
        dev = Both(mask2=0)
        mem, mpu = self.machine(dev)
        self.call(mem, mpu, self.lab['detect_io'])
        self.assertFalse(mpu.p & 1)
        self.assertEqual(mem[self.lab['usb']], 0)
        self.assertIn((3, 0x1F), dev.acia.writes)

    def test_detects_a_swiftlink(self):
        dev = Acia()
        mem, mpu = self.machine(dev)
        self.call(mem, mpu, self.lab['detect_io'])
        self.assertFalse(mpu.p & 1)
        self.assertEqual(mem[self.lab['usb']], 0)
        self.assertIn((3, 0x1F), dev.writes)

    def test_tells_a_c128_from_a_kawari(self):
        # (machine, $D030, $D03F, is a C128): a C64's VIC-II has neither register,
        # a C128's VIC-IIe has $D030 but not $D03F, and a VIC-II Kawari with its
        # extra registers on answers at $D030 but reads bit 7 of $D03F as 0.
        cases = [
            ('C64', 0xFF, 0xFF, False),
            ('C128', 0xFC, 0xFF, True),
            ('C64 with a Kawari, $D030 = $FC', 0xFC, 0x7F, False),
            ('C64 with a Kawari, $D030 = $00', 0x00, 0x00, False),
        ]
        for name, d030, d03f, c128 in cases:
            with self.subTest(name):
                mem, mpu = self.machine(OpenBus())
                vic = {0xD030: d030, 0xD03F: d03f}
                mem.subscribe_to_read(list(vic), lambda addr: vic[addr])
                self.call(mem, mpu, self.lab['init_once'])
                self.assertEqual(mem[self.lab['is128']], int(c128))
                self.assertEqual(mem[self.lab['flags']] & 1, int(c128),
                                 'the hello tells the host the machine')
                self.assertEqual(mem[self.lab['lay_count']],
                                 self.lab['LAY_C128_COUNT' if c128 else 'LAY_C64_COUNT'])

    def test_nothing_there(self):
        dev = OpenBus()
        mem, mpu = self.machine(dev)
        self.call(mem, mpu, self.lab['detect_io'])
        self.assertTrue(mpu.p & 1)


if __name__ == '__main__':
    unittest.main()
