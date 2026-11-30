#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""End-to-end test in VICE: the real .d64 and C64 program, a mock TeensyROM modem,
and the real host program in --dry-run mode.

Needs x64sc (VICE 3.x) with the C64 and 1541 ROMs installed. Run from the
repository root after `make`:

  python3 test/vice_e2e.py [--machine c64|c128] [--out DIR] [--display x11|macos]

Two ways to drive VICE's window (the default follows the platform):
  x11    headless under Xvfb; keys through xdotool, screenshots with ImageMagick's
         import.
  macos  VICE's own window on the desktop; keys are posted straight to the VICE
         process with CoreGraphics (the terminal needs the Accessibility permission
         in System Settings > Privacy & Security), screenshots come from VICE's
         monitor. Don't type into VICE while it runs.

--machine c128 runs x128 in 64 mode (needs the C128 ROMs too) and also checks the
C128's extra keys.

Run 1 (first run): the settings screen offers the mock's gateway as the host; RETURN
three times saves PETSKEY.CFG and connects. Keys are pressed through the emulated
keyboard and must arrive at the host as Linux key events. RUN/STOP+RESTORE quits.
Run 2: the saved settings connect without any typing.
Screenshots go to DIR (default build/e2e).
"""
import argparse
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODEM_PORT = 6400
HOST_PORT = 6526
DISPLAY = ':93'
MONITOR_PORT = 6510


class Fail(Exception):
    pass


def wait_for(path, text, timeout, after=0):
    end = time.time() + timeout
    while time.time() < end:
        if os.path.exists(path):
            with open(path) as f:
                content = f.read()
            if text in content[after:]:
                return
        time.sleep(0.2)
    raise Fail(f'timed out waiting for {text!r} in {os.path.basename(path)}')


def size(path):
    return os.path.getsize(path) if os.path.exists(path) else 0


class X11:
    """Xvfb, xdotool and ImageMagick."""

    def __init__(self, out, spawn):
        spawn(['Xvfb', DISPLAY, '-screen', '0', '1024x768x24'], os.path.join(out, 'xvfb.log'))
        self.env = {**os.environ, 'DISPLAY': DISPLAY}
        self.out = out

    def vice_args(self):
        return []

    def started(self, proc):
        pass

    def key(self, action, keysym):
        subprocess.run(['xdotool', action, keysym], env=self.env, check=True)

    def shot(self, name):
        subprocess.run(['import', '-display', DISPLAY, '-window', 'root', os.path.join(self.out, name)],
                       env=self.env, check=True)


class MacOS:
    """Keyboard events posted to the VICE process; screenshots from VICE's monitor."""

    # macOS virtual key codes (US layout positions), by X keysym name
    KEYCODES = {'a': 0, 'q': 12, '2': 19, 'Return': 36, 'Escape': 53, 'Shift_L': 56,
                'F5': 96, 'F9': 101, 'F11': 103, 'F10': 109, 'Page_Up': 116, 'Up': 126}
    MODIFIERS = {'Shift_L': 0x20002}       # kCGEventFlagMaskShift | left-shift device bit
    FLAGS_CHANGED = 12                     # kCGEventFlagsChanged
    NON_COALESCED = 0x100

    def __init__(self, out, spawn):
        import ctypes
        cg = ctypes.cdll.LoadLibrary(
            '/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices')
        cg.AXIsProcessTrusted.restype = ctypes.c_bool
        if not cg.AXIsProcessTrusted():
            raise Fail('this terminal may not post keyboard events: allow it under System '
                       'Settings > Privacy & Security > Accessibility')
        cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
        cg.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_bool]
        cg.CGEventSetType.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        cg.CGEventSetFlags.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        cg.CGEventPostToPid.argtypes = [ctypes.c_int, ctypes.c_void_p]
        cg.CFRelease.argtypes = [ctypes.c_void_p]
        self.cg = cg
        self.out = out
        self.flags = 0
        self.pid = None
        self.monitor = None

    def vice_args(self):
        return ['-remotemonitor', '-remotemonitoraddress', f'ip4://127.0.0.1:{MONITOR_PORT}']

    def started(self, proc):
        if self.monitor is not None:
            self.monitor.close()
        self.monitor = None
        self.pid = proc.pid
        self.flags = 0

    def key(self, action, keysym):
        down = action == 'keydown'
        code = self.KEYCODES[keysym]
        ev = self.cg.CGEventCreateKeyboardEvent(None, code, down)
        if keysym in self.MODIFIERS:
            mask = self.MODIFIERS[keysym]
            self.flags = self.flags | mask if down else self.flags & ~mask
            self.cg.CGEventSetType(ev, self.FLAGS_CHANGED)
        self.cg.CGEventSetFlags(ev, self.flags | self.NON_COALESCED)
        self.cg.CGEventPostToPid(self.pid, ev)
        self.cg.CFRelease(ev)

    def shot(self, name):
        # Entering the monitor stops the emulation; "x" lets it go on. One connection
        # stays open per VICE run: VICE gets stuck in the monitor if it's closed.
        if self.monitor is None:
            end = time.time() + 30
            while True:
                try:
                    self.monitor = socket.create_connection(('127.0.0.1', MONITOR_PORT), timeout=5)
                    break
                except OSError:
                    if time.time() > end:
                        raise Fail('could not reach the VICE monitor')
                    time.sleep(0.5)
            threading.Thread(target=self._drain, args=(self.monitor,), daemon=True).start()
        path = os.path.join(os.path.abspath(self.out), name)
        self.monitor.sendall(f'screenshot "{path}" 2\n'.encode())
        end = time.time() + 10
        while not os.path.exists(path) and time.time() < end:
            time.sleep(0.1)
        self.monitor.sendall(b'x\n')
        if not os.path.exists(path):
            raise Fail(f'VICE did not save {name}')

    @staticmethod
    def _drain(sock):
        try:
            while sock.recv(4096):
                pass
        except OSError:
            pass


def virtual_device_option(emulator):
    """VICE 3.8 renamed -virtualdev8 to -trapdevice8."""
    help_text = subprocess.run([emulator, '-help'], capture_output=True, text=True).stdout
    return '-trapdevice8' if '-trapdevice8' in help_text else '-virtualdev8'


def start_vice(disk, log, machine, display):
    # -default first: it resets everything given before it
    if machine == 'c128':
        emulator = ['x128', '-default', '-go64', '-40col', '-keymap', '1']
    else:
        emulator = ['x64sc', '-default', '-keymap', '1']
    args = [*emulator, '+sound', '-sounddev', 'dummy',
            '-acia1', '-acia1mode', '1', '-acia1base', '0xDE00', '-acia1irq', '1', '-myaciadev', '0',
            '-rsdev1', f'127.0.0.1:{MODEM_PORT}', '-rsdev1ip232', '-rsdev1baud', '38400',
            '+drive8truedrive', virtual_device_option(emulator[0]), '-attach8rw', *display.vice_args(), '-autostart', disk]
    proc = subprocess.Popen(args, env={**os.environ, 'DISPLAY': DISPLAY},
                            stdout=open(log, 'w'), stderr=subprocess.STDOUT)
    display.started(proc)
    return proc


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--machine', choices=('c64', 'c128'), default='c64')
    p.add_argument('--out')
    p.add_argument('--display', choices=('x11', 'macos'),
                   default='macos' if sys.platform == 'darwin' else 'x11')
    args = p.parse_args()
    out = args.out or os.path.join(ROOT, 'build', f'e2e-{args.machine}')
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    disk = os.path.join(out, 'petskey-remote.d64')
    shutil.copy(os.path.join(ROOT, 'build', 'petskey-remote.d64'), disk)
    host_log, modem_log = os.path.join(out, 'host.log'), os.path.join(out, 'modem.log')

    procs = []
    display = None

    def spawn(cmd, log, **kw):
        proc = subprocess.Popen(cmd, stdout=open(log, 'w'), stderr=subprocess.STDOUT, **kw)
        procs.append(proc)
        return proc

    try:
        display = (MacOS if args.display == 'macos' else X11)(out, spawn)
        key, shot = display.key, display.shot

        def tap(keysym, hold=0.25):
            key('keydown', keysym)
            time.sleep(hold)
            key('keyup', keysym)
            time.sleep(0.25)

        spawn([sys.executable, '-u', os.path.join(ROOT, 'host', 'netkbd_host.py'), '--dry-run',
               '--port', str(HOST_PORT), '--bind', '127.0.0.1',
               '--greeting', 'Typing into {hostname} ({machine})'], host_log)
        spawn([sys.executable, '-u', os.path.join(ROOT, 'test', 'mock_modem.py'),
               '--listen', str(MODEM_PORT), '--gateway', '127.0.0.1'], modem_log)
        time.sleep(1.5)

        # ---- run 1: first run, settings, keys, quit
        vice = start_vice(disk, os.path.join(out, 'vice1.log'), args.machine, display)
        procs.append(vice)
        wait_for(modem_log, "command: 'atc'", 90)           # asking for the gateway
        time.sleep(3)
        shot('1-settings.png')
        for _ in range(3):                                     # init, host (= gateway), port
            tap('Return', 0.1)
            time.sleep(0.5)
        wait_for(modem_log, f'connected to 127.0.0.1:{HOST_PORT}', 90)
        wait_for(host_log, 'keymap received from the C64', 30)
        wait_for(host_log, f'hello from a {args.machine.upper()}', 5)
        time.sleep(1.5)
        shot('2-connected.png')

        if args.machine == 'c128':
            # VICE's positional C128 keymap: F10 = TAB, F9 = ESC, F5 = HELP, F11 = ALT,
            # Up = cursor up: all three K lines. Keypad keys sit on the same lines, but
            # keypad presses from xdotool never reach x128 under Xvfb, so they aren't
            # tested here. (VICE's keymap also swaps keypad + and - against the matrix.)
            missing = []
            for keysym, expect in (('F10', 'KEY_TAB'), ('F9', 'KEY_ESC'), ('Up', 'KEY_UP'),
                                   ('F11', 'KEY_LEFTALT'), ('F5', 'KEY_F9')):
                mark = size(host_log)
                tap(keysym)
                try:
                    wait_for(host_log, f'{expect} up', 5, mark)
                except Fail:
                    missing.append(f'{keysym}->{expect}')
            if missing:
                raise Fail(f'C128 keys that did not arrive: {missing}')
            mark = size(host_log)
            key('keydown', 'F10')
            time.sleep(0.4)
            shot('2b-tab-held.png')
            key('keyup', 'F10')
            wait_for(host_log, 'KEY_TAB up', 10, mark)

        mark = size(host_log)
        tap('a')
        wait_for(host_log, 'KEY_A up', 10, mark)

        mark = size(host_log)
        key('keydown', 'Shift_L')
        time.sleep(0.3)
        key('keydown', '2')
        time.sleep(0.5)
        shot('3-shift-2.png')
        key('keyup', '2')
        time.sleep(0.2)
        key('keyup', 'Shift_L')
        wait_for(host_log, 'KEY_LEFTSHIFT up', 10, mark)
        with open(host_log) as f:
            events = [l.strip() for l in f.read()[mark:].splitlines() if l.strip().startswith('KEY_')]
        expected = ['KEY_LEFTSHIFT down', 'KEY_APOSTROPHE down', 'KEY_APOSTROPHE up', 'KEY_LEFTSHIFT up']
        if events != expected:
            raise Fail(f'SHIFT+2 gave {events}, expected {expected}')

        mark = size(host_log)
        tap('Page_Up')                                         # RESTORE: Tab
        wait_for(host_log, 'KEY_TAB up', 10, mark)

        mark = size(host_log)
        key('keydown', 'Escape')                               # RUN/STOP + RESTORE: quit
        time.sleep(0.4)
        tap('Page_Up')
        key('keyup', 'Escape')
        wait_for(host_log, 'C64 signed off', 10, mark)
        wait_for(modem_log, 'hang up: +++', 15)
        time.sleep(2)
        shot('4-quit.png')
        vice.send_signal(signal.SIGTERM)
        vice.wait(10)

        # ---- run 2: saved settings connect on their own
        mark_modem = size(modem_log)
        vice = start_vice(disk, os.path.join(out, 'vice2.log'), args.machine, display)
        procs.append(vice)
        wait_for(modem_log, f'connected to 127.0.0.1:{HOST_PORT}', 90, mark_modem)
        wait_for(host_log, 'keymap received from the C64', 30, mark)
        time.sleep(1.5)
        shot('5-reconnected.png')
        mark = size(host_log)
        tap('q')
        wait_for(host_log, 'KEY_Q up', 10, mark)
        print('PASS')
        return 0
    except Fail as e:
        print('FAIL:', e)
        try:
            if display:
                display.shot('failure.png')
        except Exception:
            pass
        return 1
    finally:
        for proc in reversed(procs):
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.kill()


if __name__ == '__main__':
    sys.exit(main())
