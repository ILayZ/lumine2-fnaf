"""In-process extension for LumineResearch/Lumine2 client at 5c02a77."""
import argparse
import ctypes
from datetime import datetime, timezone
import json
from ctypes import wintypes as wt
import os
import sys
from pathlib import Path
import threading
import time
from urllib.request import build_opener, ProxyHandler, HTTPRedirectHandler
from urllib.error import URLError
from uuid import uuid4

ROOT = Path(__file__).resolve().parent
BASE_URL = "http://127.0.0.1:18000"
TASK = ("In Security Breach, two arcade breakers are already active. Find the "
        "remaining West Arcade breaker, interact when prompted, then reach "
        "the final switch in the maintenance hallway. Avoid enemies. "
        "Move with WASD, turn with mouse, sprint with Shift, interact with E. "
        "Do nothing in menus or if gameplay is interrupted.")


class DrainController:
    """Keep track of an abandoned upstream call until its worker returns.

    StopController.call() abandons its wait on stop, not the underlying HTTP
    worker. A new arm must not race the previous server completion/reset.
    """
    def __init__(self, base):
        self.base = base
        self.event = base.event
        self.lock = threading.Lock()
        self._active = 0

    @property
    def busy(self):
        with self.lock:
            return self._active > 0

    def __enter__(self):
        self.base.__enter__()
        return self

    def __exit__(self, *exc):
        return self.base.__exit__(*exc)

    def wait(self, seconds):
        return self.base.wait(seconds)

    def check(self):
        return self.base.check()

    def call(self, operation, *args, **kwargs):
        def tracked(*a, **kw):
            with self.lock:
                # A deferred thread starting after stop must not send anything.
                if self.event.is_set():
                    raise KeyboardInterrupt
                self._active += 1
            try:
                return operation(*a, **kw)
            finally:
                with self.lock:
                    self._active -= 1
        return self.base.call(tracked, *args, **kwargs)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def health():
    # Fixed local SSH endpoint, no proxies, redirects, credentials or frames.
    opener = build_opener(ProxyHandler({}), NoRedirect())
    with opener.open(BASE_URL + '/health', timeout=1) as response:
        body = response.read(64 * 1024 + 1)
    if len(body) > 64 * 1024:
        raise ValueError('Health response too large')
    data = json.loads(body)
    if (not isinstance(data, dict) or data.get('engine') != 'sash'
            or data.get('status') != 'ok' or type(data.get('busy')) is not bool):
        raise ValueError('Expected pinned SASH health with boolean busy flag')
    # Pinned SASH keeps status='ok' even while busy.
    return 'busy' if data['busy'] else 'ok'


def wait_for_idle(gate, read_health=health, seconds=10, *, clock=time.monotonic):
    """Wait boundedly for dedicated server to become idle; never send a reset here."""
    end = min(gate.deadline, clock() + seconds)
    while True:
        gate.check()
        try:
            status = read_health()
        except URLError as exc:
            # Refused/timeout during start may be transient. HTTP errors are
            # not evidence that the endpoint is the expected server.
            if getattr(exc, 'code', None) is not None:
                raise RuntimeError('SASH health HTTP error') from None
        except TimeoutError:
            pass
        else:
            gate.check()
            if status == 'ok':
                return
            if status != 'busy':
                raise RuntimeError('Unexpected SASH health status')
        remaining = end - clock()
        if remaining <= 0:
            raise RuntimeError('SASH health did not become idle; check SSH tunnel or wait before F8')
        gate.event.wait(min(0.25, remaining))


class SessionJournal:
    """Metadata-only local journal; upstream writes full per-arm step logs."""
    def __init__(self, root):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=False)
        self.arm = 0
        self.lock = threading.RLock()

    def event(self, event):
        # Failure events can come from the worker while pause/stop comes from
        # the hotkey loop. Serialize append and arm identity.
        with self.lock:
            row = dict(timestamp=datetime.now(timezone.utc).isoformat(timespec='milliseconds'),
                       arm=self.arm, event=event)
            with (self.root / 'events.jsonl').open('a', encoding='utf-8') as out:
                out.write(json.dumps(row) + '\n')

    def new_arm(self):
        with self.lock:
            self.arm += 1
            self.event('arm_requested')
            return self.root / f'arm-{self.arm:03d}.jsonl'


class Gate:
    """One per run. Serialize injection with cancellation, including button-up."""
    def __init__(self, backend, event, focused, deadline):
        self.backend, self.event = backend, event
        self.focused, self.deadline = focused, deadline
        self.lock = threading.RLock()
        self.down = set()

    def stop(self):
        self.event.set()
        with self.lock:
            for method, name in list(self.down):
                if getattr(self.backend, method)(name, False):
                    self.down.remove((method, name))

    def check(self):
        if self.event.is_set() or time.monotonic() >= self.deadline or not self.focused():
            self.stop()
            raise KeyboardInterrupt

    def button(self, method, name, pressed):
        with self.lock:
            token = method, name
            if pressed:
                self.check()
                self.down.add(token)
            elif token not in self.down:
                return True
            ok = getattr(self.backend, method)(name, pressed)
            if ok and not pressed:
                self.down.discard(token)
            if not ok:
                self.stop()
            return ok

    def set_key(self, key, pressed):
        if key not in {'w','a','s','d','e','f','r','q','space','shift','ctrl','c','1','2','3','4'}:
            return True
        return self.button('set_key', key, pressed)

    def set_mouse_button(self, button, pressed):
        return self.button('set_mouse_button', button, pressed)

    def move_mouse(self, dx, dy):
        with self.lock:
            self.check()
            return self.backend.move_mouse(dx, dy)

    def scroll(self, clicks):
        with self.lock:
            self.check()
            return self.backend.scroll(clicks)


def play(cli, run, env, controller, gate, args, hwnd, log_path=None, journal=None):
    original = env.GeneralGameEnv
    class SteamEnv(original):
        def refocus_game_window(self):
            gate.check()
            return False

        def _assert_game_focus(self):
            gate.check()
            return False

        def _read_observation(self, *a, **kw):
            gate.check()
            frame = super()._read_observation(*a, **kw)
            gate.check()
            return frame

    old_controller = cli.StopController
    try:
        cli.StopController = lambda: controller
        env.inputs = gate
        env.GeneralGameEnv = SteamEnv
        argv = ['--game', 'security_breach_en', '--instruction', args.task,
                '--config', str(ROOT/'live.json'), '--window-id', str(hwnd),
                '--start-delay', '0', '--frame-size', '1024x576',
                '--monitor-index', str(args.monitor), '--model-api-url', BASE_URL]
        wait_for_idle(gate)
        if log_path is not None:
            argv += ['--execution-data-path', str(log_path)]
        run.main(argv)
    except KeyboardInterrupt:
        pass
    except Exception:
        gate.stop()
        if journal is not None:
            journal.event('arm_failed')
        raise
    finally:
        gate.stop()
        env.GeneralGameEnv, env.inputs = original, gate.backend
        cli.StopController = old_controller


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--monitor', type=int, default=1)
    parser.add_argument('--task', default=TASK)
    args = parser.parse_args()
    if os.name != 'nt':
        parser.error('Requires Windows')
    os.environ['NO_PROXY'] = '127.0.0.1,localhost'
    os.environ['no_proxy'] = os.environ['NO_PROXY']
    os.environ['POINTER_CONFINE'] = '0'
    sys.path.insert(0, str(Path.cwd()))
    from lumine2_client import cli, run
    from lumine2_client.env import game_env as env
    cli.GAME_ROOT = ROOT/'games'
    desktop = env.desktop
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    def pid(h):
        value = wt.DWORD()
        user.GetWindowThreadProcessId(h, ctypes.byref(value))
        return value.value

    print('Switch to the Steam Remote Play game within 6 seconds to identify it.')
    time.sleep(6)
    hwnd = desktop.foreground_window()
    owner = pid(hwnd)
    title = desktop.window_title(hwnd)
    if not hwnd or not owner or not title:
        raise SystemExit('No titled game window selected.')
    print('Selected:', repr(title), hex(hwnd), 'PID', owner)
    if input('Return to this console. Confirm ONLY the Steam game by typing FNAF: ') != 'FNAF':
        return

    def focused():
        return desktop.foreground_window() == hwnd and pid(hwnd) == owner

    journal = SessionJournal(Path.cwd() / "execution_data" / ("fnaf-" + uuid4().hex))
    print("Session logs:", journal.root)
    registered = []
    worker = gate = deadline = controller = None
    waiting_for_drain = False
    msg = wt.MSG()
    try:
        # Register sprint/crouch combinations too. F9 is additionally polled.
        for modifiers in (0, 2, 4, 6):
            for key in (8, 9):
                ident = 16 * modifiers + key
                if not user.RegisterHotKey(None, ident, 0x4000 | modifiers, 0x70 + key - 1):
                    if not modifiers:
                        raise ctypes.WinError(ctypes.get_last_error())
                    print('Unavailable modified hotkey:', modifiers, key)
                    continue
                registered.append(ident)
        print('Paused. Focus gameplay and press F8. F9 exits. 120 s from first F8.')
        while True:
            if user.GetAsyncKeyState(0x78) & 0x8000:
                if gate:
                    gate.stop()
                journal.event("f9_stop")
                break
            if deadline and time.monotonic() >= deadline:
                if gate:
                    gate.stop()
                print('Time limit reached.')
                journal.event('deadline_stop')
                break
            if worker and not worker.is_alive():
                gate.stop()
                if gate.down:
                    raise RuntimeError('Input release failed. Check keyboard and mouse.')
                if controller.busy:
                    if not waiting_for_drain:
                        journal.event('waiting_for_drain')
                        print('Paused; waiting for the outstanding model call to drain.')
                        waiting_for_drain = True
                else:
                    if waiting_for_drain:
                        journal.event('model_call_drained')
                    waiting_for_drain = False
                    worker = None
                    journal.event('arm_finished')
                    print('Paused. F8 resumes with fresh model history.')
            if worker and not gate.event.is_set() and not focused():
                gate.stop()
                print('Focus lost. Stopping control.')
                journal.event('focus_lost')
            if not user.PeekMessageW(ctypes.byref(msg), None, 0x312, 0x312, 1):
                time.sleep(.005)
                continue
            if msg.wParam % 16 == 9:
                if gate:
                    gate.stop()
                journal.event("f9_stop")
                break
            if worker:
                if gate.event.is_set():
                    print("F8 ignored while the previous arm is stopping or draining.")
                else:
                    gate.stop()
                    journal.event("pause_requested")
            elif focused():
                deadline = deadline or time.monotonic()+120
                controller = DrainController(cli.StopController())
                gate = Gate(env.inputs, controller.event, focused, deadline)
                path = journal.new_arm()
                worker = threading.Thread(target=play, args=(
                    cli, run, env, controller, gate, args, hwnd, path, journal), daemon=True)
                worker.start()
            else:
                print('F8 ignored. Focus the selected Steam window.')
    finally:
        if gate:
            gate.stop()
        for key in registered:
            user.UnregisterHotKey(None, key)
        if worker:
            worker.join(2)
        if gate and gate.down:
            gate.stop()
            if gate.down:
                print('WARNING: release failed for', gate.down)
        journal.event('launcher_stopped')
        print('Control stopped.')


if __name__ == '__main__':
    main()
