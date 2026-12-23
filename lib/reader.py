"""reads clips in the background, in helpers of their own: low priority, and frozen while the
window needs the computer"""
import json
import os
import signal
import subprocess
import sys
import threading

from lib import film

HELPERS = 2


def work():
    """a helper: one clip per line in, one answer per line out"""
    if hasattr(os, "nice"):
        os.nice(15)
    if sys.platform.startswith("linux"):
        import ctypes
        ctypes.CDLL(None).prctl(1, signal.SIGKILL)       # never outlives the window
    for line in sys.stdin:
        job = json.loads(line)
        try:
            ok = film.prepare(job["path"], job["cache"], threading.Event()) is not None
        except Exception:
            ok = False
        print(json.dumps(ok), flush=True)


def _spawn():
    cmd = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, os.path.abspath(sys.modules["main"].__file__
           if "main" in sys.modules else sys.argv[0])]
    extra = film.quiet() if os.name == "nt" else {"start_new_session": True}
    return subprocess.Popen(cmd + ["--read"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True, encoding="utf-8", errors="surrogateescape",
                            env={**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}, **extra)


def _signal(p, name):
    try:
        if os.name != "nt":
            os.killpg(p.pid, getattr(signal, name))      # the helper and its ffmpeg
        elif name == "SIGKILL":
            p.kill()
    except (ProcessLookupError, PermissionError):
        pass


class Reader:
    def __init__(self):
        self.cond = threading.Condition()
        self.turn = 0                 # a new folder makes the old threads leave
        self.clips, self.pending, self.active, self.helpers = [], [], {}, set()
        self.near, self.busy, self.hold = [], False, False

    @property
    def left(self):
        return len(self.pending) + len(self.active)

    def start(self, clips, cache):
        self.stop()
        with self.cond:
            self.clips = clips
            self.pending = [i for i, c in enumerate(clips) if not c.ready]
            self.near, self.busy, self.hold = [], False, False
            for _ in range(min(HELPERS, len(self.pending))):
                threading.Thread(target=self._run, args=(self.turn, cache), daemon=True).start()

    def stop(self):
        with self.cond:
            self.turn += 1
            self.pending, self.active = [], {}
            for p in self.helpers:
                _signal(p, "SIGKILL")
            self.helpers = set()
            self.cond.notify_all()

    def steer(self, near=None, busy=None, hold=None):
        """near: clips needed soon. busy: the window is playing or being dragged. hold: rendering"""
        with self.cond:
            self.near = self.near if near is None else near
            self.busy = self.busy if busy is None else busy
            self.hold = self.hold if hold is None else hold
            self._freeze()
            self.cond.notify_all()

    def _freeze(self):
        """while the window is busy only one helper goes on, and only for a clip needed soon"""
        go = set(self.active)
        if self.hold:
            go = set()
        elif self.busy:
            soon = [i for i in self.near if i in self.active][:1]
            if not soon and any(i in self.pending for i in self.near):
                soon = list(self.active)[:1]             # let it finish, then take the near one
            go = set(soon)
        for i, p in self.active.items():
            _signal(p, "SIGCONT" if i in go else "SIGSTOP")

    def _next(self):
        if self.hold or not self.pending:
            return None
        soon = [i for i in self.near if i in self.pending]
        if self.busy and self.active:
            return None
        return soon[0] if soon else None if self.busy else self.pending[0]

    def _run(self, turn, cache):
        p = None
        try:
            while True:
                with self.cond:
                    while turn == self.turn and self.pending and self._next() is None:
                        self.cond.wait()
                    if turn != self.turn or not self.pending:
                        return
                    i = self._next()
                    self.pending.remove(i)
                    if p is None or p.poll() is not None:
                        self.helpers.discard(p)
                        p = _spawn()
                        self.helpers.add(p)
                    self.active[i] = p
                    self._freeze()
                clip, ok = self.clips[i], False
                try:
                    p.stdin.write(json.dumps({"path": clip.path, "cache": cache}) + "\n")
                    p.stdin.flush()
                    ok = p.stdout.readline().strip() == "true"
                except OSError:
                    pass
                with self.cond:
                    if turn != self.turn:
                        return
                    try:
                        if ok:
                            clip.load()
                    except Exception:
                        pass              # stays on its few frames
                    self.active.pop(i, None)
                    self._freeze()
                    self.cond.notify_all()
        finally:
            if p is not None:
                _signal(p, "SIGKILL")
                p.stdin.close()
                p.stdout.close()
                p.wait()
                with self.cond:
                    self.helpers.discard(p)
