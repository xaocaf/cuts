import hmac
import json
import os
import random
import secrets
import subprocess
import sys

if __name__ == "__main__" and sys.argv[1:] == ["--read"]:      # a background helper, no window
    from lib.reader import work
    work()
    sys.exit()

import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor

import webview
from flask import Flask, Response, abort, jsonify, render_template, request, send_file

from lib import draft, film, render
from lib.film import CutsError, Stopped
from lib.reader import Reader

# pyinstaller unpacks data files into _MEIPASS
BASE_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
GUI_DIR = os.path.join(BASE_DIR, "gui")
ASSET_DIR = os.path.join(GUI_DIR, "assets")

server = Flask(__name__, static_folder=ASSET_DIR, static_url_path="/assets", template_folder=GUI_DIR)
server.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
server.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024

# new token every launch, required on every post
TOKEN = secrets.token_urlsafe(32)
# blocks dns rebinding
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
# unsafe-eval is needed by pywebview's dom events (drag and drop), inline and outside scripts stay blocked
CSP = ("default-src 'none'; script-src 'self' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data:; font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
       "frame-ancestors 'none'")
CHUNK = 30          # preview frames sent at a time
SITE = "https://xaocaf.github.io"
OUT = "cuts"        # folder made next to the clips for the reels and the plan
LOOK = {"sky": (0.0, 1.0), "contrast": (0.8, 1.6), "grain": (0.0, 0.08), "vignette": (0.0, 0.8)}

_lock = threading.RLock()
reader = Reader()
_job = {"kind": None, "stop": threading.Event(), "thread": None, "done": 0, "total": 0, "shot": 0,
        "error": None, "file": None, "early": {}}
_state = {"directory": None, "clips": [], "seed": 0, "target": 0.0, "settings": dict(render.SETTINGS), "shots": []}


def _hostname(host):
    colon = host.rfind(":")
    return host[:colon] if colon > host.rfind("]") else host


@server.before_request
def guard():
    if _hostname(request.host) not in ALLOWED_HOSTS:
        abort(403)
    if request.method not in ("GET", "HEAD"):
        supplied = request.headers.get("X-Cuts-Token", "").encode("utf-8", "replace")
        if not hmac.compare_digest(supplied, TOKEN.encode()):
            abort(403)


@server.after_request
def add_headers(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = CSP
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    return response


@server.errorhandler(CutsError)
@server.errorhandler(ValueError)
@server.errorhandler(KeyError)
@server.errorhandler(TypeError)
def failed(e):
    return jsonify({"error": str(e) if isinstance(e, CutsError) else "invalid request"}), 400


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValueError
    return data


@server.route("/")
def landing():
    return render_template("index.html", token=TOKEN)


# ----------------------------------------------------------------------------- one job at a time
def busy():
    t = _job["thread"]
    return t is not None and t.is_alive()


def start(kind, work, total=0):
    with _lock:
        if busy():
            raise CutsError("still working")
        _job.update(kind=kind, stop=threading.Event(), done=0, total=total, shot=0, error=None, file=None, early={})
        stop = _job["stop"]

        def run():
            try:
                work(stop)
            except Stopped:
                _job["error"] = "stopped"
            except CutsError as e:
                _job["error"] = str(e)
            except Exception as e:
                print("cuts:", repr(e), file=sys.stderr)
                _job["error"] = "something went wrong"

        _job["thread"] = threading.Thread(target=run, daemon=True)
        _job["thread"].start()


def halt():
    _job["stop"].set()
    t = _job["thread"]
    for _ in range(150):
        if t is None or not t.is_alive():
            break
        film.stop_readers()
        t.join(0.1)


@server.route("/status", methods=["POST"])
def status():
    running = busy()              # read before the numbers, so "finished" is never early
    return jsonify({"running": running, **{k: _job[k] for k in ("kind", "done", "total", "shot", "error", "file")},
                    "early": [[i, c.describe()["thumbs"], c.describe()["v"]] for i, c in list(_job["early"].items())]})


@server.route("/stop", methods=["POST"])
def stop_job():
    halt()
    if request.get_json(silent=True) == {"leave": True}:
        reader.stop()
    return jsonify({})


# ----------------------------------------------------------------------------- the folder
def choose_directory():
    dialog = webview.FileDialog.FOLDER if hasattr(webview, "FileDialog") else webview.FOLDER_DIALOG
    picked = webview.windows[0].create_file_dialog(dialog)
    return picked[0] if picked else None


def open_folder(directory):
    film.need_ffmpeg()
    directory = os.path.realpath(directory)
    if not os.path.isdir(directory):
        raise CutsError("drop a folder")
    paths = film.list_clips(directory)
    if not paths:
        raise CutsError("no videos in this folder")
    start("open", lambda stop: _read(directory, paths, stop), len(paths))


def _read(directory, paths, stop):
    reader.stop()
    cache = film.folder_cache(directory)
    film.prune()

    def one(item):
        i, path = item
        if stop.is_set():
            return None
        try:
            clip = film.peek(path, cache)
            if clip:
                _job["early"][i] = clip
            return clip
        except Stopped:
            return None
        except Exception:
            return None              # a file that isn't really a video
        finally:
            _job["done"] += 1

    with ThreadPoolExecutor(min(4, os.cpu_count() or 2)) as pool:
        clips = [c for c in pool.map(one, enumerate(paths)) if c]
    if stop.is_set():
        raise Stopped()
    if not clips:
        raise CutsError("can't read these videos")
    film.tidy(cache, clips)
    saved = draft.read_plan(os.path.join(directory, OUT, "plan.json"), clips)
    if saved:
        seed, target, settings, shots = saved
    else:
        seed, settings = random.randrange(100000), {}
        target, segs = draft.draft(clips, seed) if all(c.ready for c in clips) else (0.0, draft.simple(clips))
        shots = [draft.clean(s, clips) for s in segs]
    if stop.is_set():
        raise Stopped()
    with _lock:
        _state.update(directory=directory, clips=clips, seed=seed, target=target, shots=shots,
                      settings=look_settings(_look_of(settings)))
    reader.start(clips, cache)


def _look_of(settings):
    """the four sliders, from the settings of a plan"""
    out = {}
    for k in ("contrast", "grain", "vignette"):
        out[k] = settings.get(k, render.SETTINGS[k])
    try:
        red = float(str(settings.get("mix", "0.299")).split(",")[0])
    except ValueError:
        red = 0.299
    out["sky"] = (red - 0.299) / 0.301
    return out


def look_settings(look):
    v = {k: min(hi, max(lo, draft._finite(look[k]))) for k, (lo, hi) in LOOK.items()}
    mix = f"{0.299 + 0.301 * v['sky']:.4f},{0.587 - 0.287 * v['sky']:.4f},{0.114 - 0.014 * v['sky']:.4f}"
    return {**render.SETTINGS, "mix": mix, "contrast": v["contrast"], "grain": v["grain"], "vignette": v["vignette"]}


@server.route("/open", methods=["POST"])
def choose():
    if busy():
        raise CutsError("still working")
    directory = choose_directory()
    if not directory:
        return jsonify({"cancel": True})
    open_folder(directory)
    return jsonify({"total": _job["total"]})


def _on_drop(window, event):
    # paths come from the os drop event, the page can't fake them
    files = (event.get("dataTransfer") or {}).get("files") or []
    paths = [f["pywebviewFullPath"] for f in files if f.get("pywebviewFullPath")]
    try:
        if len(paths) != 1:
            raise CutsError("drop one folder")
        open_folder(paths[0])
        result = {"total": _job["total"]}
    except CutsError as e:
        result = {"error": str(e)}
    window.run_js(f"window.cutsDropped && window.cutsDropped({json.dumps(result)})")


def _listen_for_drops(window):
    from webview.dom import DOMEventHandler
    window.dom.body.on("drop", DOMEventHandler(lambda e: _on_drop(window, e), True, True))


@server.route("/project", methods=["POST"])
def project():
    if busy() or not _state["clips"]:
        raise CutsError("nothing is open")
    return jsonify({
        "chunk": CHUNK, "seed": _state["seed"], "look": _look_of(_state["settings"]), "shots": _state["shots"],
        "clips": [c.describe() for c in _state["clips"]]})


@server.route("/reading", methods=["POST"])
def reading():
    """what was read since the window last asked; it also says what it needs next"""
    data, clips = body(), _state["clips"]
    index = lambda k: [i for i in data[k] if type(i) is int and 0 <= i < len(clips)]
    reader.steer(near=index("near"), busy=bool(data["busy"]))
    left = reader.left
    return jsonify({"left": left, "total": len(clips), "ready": {i: clips[i].describe() for i in index("want") if clips[i].ready}})


@server.route("/picks", methods=["POST"])
def picks():
    """the real picks, once everything is read"""
    if reader.left or not _state["clips"]:
        raise CutsError("still reading")
    seed = random.randrange(100000)
    _state["target"], segs = draft.draft(_state["clips"], seed)
    return jsonify({"seed": seed, "shots": [draft.clean(s, _state["clips"]) for s in segs]})


@server.route("/early/<int:i>")
def early(i):
    """thumbnails of a clip that is ready while the others are still being read"""
    if i not in _job["early"]:
        abort(404)
    return send_file(_job["early"][i].sprite, mimetype="image/jpeg")


def clip_at(i):
    clips = _state["clips"]
    if not 0 <= i < len(clips):
        abort(404)
    return clips[i]


@server.route("/thumbs/<int:i>")
def thumbs(i):
    return send_file(clip_at(i).sprite, mimetype="image/jpeg")


@server.route("/index/<int:i>")
def index(i):
    """the size of every preview frame, then the brightness counts for the auto levels"""
    c = clip_at(i)
    if not c.ready:
        abort(404)
    return Response(c.sizes.astype("<u4").tobytes() + c.hist.astype("<u2").tobytes(), mimetype="application/octet-stream")


@server.route("/frames/<int:i>/<int:chunk>")
def frames(i, chunk):
    c = clip_at(i)
    if not c.ready or chunk * CHUNK >= len(c.sizes):
        abort(404)
    return Response(c.frames(chunk * CHUNK, CHUNK), mimetype="application/octet-stream")


@server.route("/keys/<int:i>")
def keys(i):
    """the few frames shown until the clip is read"""
    return send_file(clip_at(i).file(".k.mjpg"), mimetype="application/octet-stream")


# ----------------------------------------------------------------------------- editing
def take(data):
    """the edit as the window has it, checked"""
    shots = data["shots"]
    if not _state["clips"] or not isinstance(shots, list) or not 0 < len(shots) <= 5000:
        raise ValueError
    return [draft.clean(s, _state["clips"]) for s in shots], look_settings(data["look"])


def out_folder():
    path = os.path.join(_state["directory"], OUT)
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        raise CutsError("can't write in this folder") from None
    return path


@server.route("/save", methods=["POST"])
def save():
    data = body()
    with _lock:
        if busy() and _job["kind"] == "open":
            raise CutsError("still working")
        shots, settings = take(data)
        seed = int(data["seed"])
        path = os.path.join(out_folder(), "plan.json")
        try:
            draft.write_plan(path, seed, _state["target"], settings, shots, _state["clips"])
        except OSError:
            raise CutsError("can't write in this folder") from None
        _state.update(shots=shots, settings=settings, seed=seed)
    return jsonify({})


@server.route("/draft", methods=["POST"])
def new_draft():
    """new picks for everything that isn't held; removed shots stay removed, the order stays"""
    shots, _ = take(body())
    if reader.left:
        raise CutsError("still reading")
    seed = random.randrange(100000)
    target, segs = draft.draft(_state["clips"], seed)
    fresh = {(s["clip"], s["part"]): draft.clean(s, _state["clips"]) for s in segs}
    out = []
    for s in shots:
        new = fresh.get((s["clip"], s["part"]))
        out.append(s if s["lock"] or new is None else {**new, "keep": s["keep"]})
    _state["target"] = target
    return jsonify({"seed": seed, "shots": out})


@server.route("/moment", methods=["POST"])
def moment():
    s = draft.clean(body(), _state["clips"])
    r = draft.another(_state["clips"][s["clip"]], s["start"], s["dur"] * s["speed"])
    if not r:
        raise CutsError("this clip is too short")
    return jsonify(draft.clean({**s, "start": r["start"], "focus": r["focus"]}, _state["clips"]))


@server.route("/render", methods=["POST"])
def make():
    film.need_ffmpeg()
    shots, settings = take(body())
    kept = [s for s in shots if s["keep"]]
    if not kept:
        raise CutsError("the strip is empty")
    folder, clips = out_folder(), list(_state["clips"])

    def work(stop):
        n = 1
        while any(os.path.lexists(os.path.join(folder, f"reel-{n}.mp4{x}")) for x in ("", ".part")):      # never over an older reel
            n += 1
        out = os.path.join(folder, f"reel-{n}.mp4")

        def progress(shot, done, total):
            _job.update(shot=shot, done=done, total=total)

        t = time.time()
        reader.steer(hold=True)              # the render gets the whole computer
        try:
            render.render(kept, clips, settings, out, stop, progress)
        finally:
            reader.steer(hold=False)
        print(f"cuts: {out} in {time.time() - t:.0f}s", file=sys.stderr)
        _job["file"] = out

    start("render", work)
    return jsonify({})


@server.route("/show", methods=["POST"])
def show():
    """the folder of the finished reel, in the file manager"""
    path = _job["file"]
    if not path or not os.path.exists(path):
        raise CutsError("the reel is gone")
    folder = os.path.dirname(path)
    if sys.platform.startswith("win"):
        os.startfile(folder)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", folder],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return jsonify({})


@server.route("/site", methods=["POST"])
def site():
    """the author's page, in the normal browser; the address never comes from the window"""
    if not webbrowser.open(SITE):
        raise CutsError("xaocaf.github.io")
    return jsonify({})


def main():
    window = webview.create_window("cuts", server, width=1280, height=860, min_size=(420, 560),
                                   background_color="#000000", maximized=True)
    window.events.loaded += lambda: _listen_for_drops(window)
    if sys.platform.startswith("linux"):
        webview.start(gui="qt")
    else:
        webview.start()
    reader.stop()
    halt()          # closing the window stops a render and cleans up after it


if __name__ == "__main__":
    main()
