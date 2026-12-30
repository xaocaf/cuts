import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import unittest.mock

TMP = tempfile.mkdtemp(prefix="cuts-test-")
os.environ["XDG_CACHE_HOME"] = os.path.join(TMP, "cache")
os.environ["LOCALAPPDATA"] = os.path.join(TMP, "cache")

import main
from lib import draft, film, reader, render


def make(path, seconds, size="360x640", source="testsrc2"):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"{source}=s={size}:r=30:d={seconds}",
                    "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", path], check=True)


def make_numbered(path, seconds=0.5, fps=30):
    import numpy as np
    raw = b"".join(np.full((64, 64), 8 + i * 6, np.uint8).tobytes() for i in range(round(seconds * fps)))
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "gray", "-s", "64x64",
                    "-r", str(fps), "-i", "-", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
                    "-crf", "0", path], input=raw, check=True)


def frames_of(path):
    out = subprocess.check_output(["ffprobe", "-v", "error", "-count_frames", "-show_entries",
                                   "stream=codec_type,width,height,nb_read_frames", "-of", "json", path])
    return json.loads(out)["streams"]


class Cuts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = os.path.join(TMP, "clips")
        os.makedirs(cls.src)
        make(f"{cls.src}/a.mp4", 3)
        make(f"{cls.src}/b 'odd'.mp4", 0.7)
        make(f"{cls.src}/c.mp4", 10, "640x360")
        with open(f"{cls.src}/broken.mp4", "wb") as fh:
            fh.write(b"not a video")
        with open(f"{cls.src}/notes.txt", "w") as fh:
            fh.write("x")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(TMP, ignore_errors=True)

    def setUp(self):
        self.web = main.server.test_client()
        shutil.rmtree(f"{self.src}/cuts", ignore_errors=True)
        self.open(self.src)

    def tearDown(self):
        main.reader.stop()
        main.halt()

    def post(self, path, data=None, token=main.TOKEN, **kw):
        return self.web.post(path, json=data or {}, headers={"X-Cuts-Token": token}, **kw)

    def settle(self):
        for _ in range(1200):
            s = self.post("/status").get_json()
            if not s["running"]:
                return s
            time.sleep(0.1)
        self.fail("never finished")

    def read(self):
        for _ in range(600):
            if not main.reader.left:
                return
            time.sleep(0.1)
        self.fail("never read")

    def open(self, folder, read=True):
        main.open_folder(folder)
        s = self.settle()
        self.assertIsNone(s["error"])
        if read:
            self.read()
        self.project = self.post("/project").get_json()

    def edit(self, **kw):
        return {"seed": self.project["seed"], "look": self.project["look"], "shots": self.project["shots"], **kw}

    # ------------------------------------------------------------------ safety
    def test_token_and_host_are_required(self):
        self.assertEqual(self.post("/status", token="x").status_code, 403)
        self.assertEqual(self.web.post("/status").status_code, 403)
        self.assertEqual(self.web.get("/", headers={"Host": "evil.example"}).status_code, 403)
        self.assertEqual(self.web.get("/", headers={"Host": "localhost:1234"}).status_code, 200)

    def test_author_link(self):
        with unittest.mock.patch.object(main.webbrowser, "open", return_value=True) as seen:
            self.assertEqual(self.post("/site", {"url": "https://evil.example"}).status_code, 200)
            self.assertEqual(self.post("/site", token="x").status_code, 403)
        seen.assert_called_once_with("https://xaocaf.github.io")

    def test_bad_edits_are_refused(self):
        shot = self.project["shots"][0]
        for bad in ({"clip": 99}, {"clip": "0"}, {"clip": -1}, {"start": "nan"}, {"dur": None}, {"focus": [1]},
                    {"clip": True}):
            r = self.post("/save", self.edit(shots=[{**shot, **bad}]))
            self.assertEqual(r.status_code, 400, bad)
        self.assertEqual(self.post("/save", self.edit(shots=[])).status_code, 400)
        self.assertEqual(self.post("/save", {}).status_code, 400)
        self.assertFalse(os.path.exists(f"{self.src}/cuts/plan.json"))

    def test_shots_stay_inside_their_clip(self):
        s = draft.clean({"clip": 0, "start": 99, "dur": 99, "speed": 0.01, "amt": 9, "focus": [-4, 7]},
                        main._state["clips"])
        L = main._state["clips"][0].seconds
        self.assertLessEqual(s["start"] + s["dur"] * s["speed"], L + 0.01)
        self.assertEqual((s["speed"], s["amt"], s["focus"], s["zoom"]), (0.25, 1.0, [0, 1], "none"))

    def test_speed_is_checked_and_kept_inside_its_clip(self):
        clips, L = main._state["clips"], main._state["clips"][0].seconds
        base = {"clip": 0, "start": 0.0, "dur": 1.0}
        self.assertEqual(draft.clean(base, clips)["speed"], 1.0)
        for speed in (0.25, 0.5, 0.75, 1.0, 1.25, 1.5):
            s = draft.clean({**base, "speed": speed, "start": 99, "dur": 99}, clips)
            self.assertEqual(s["speed"], speed)
            self.assertGreaterEqual(s["start"], 0.0)
            self.assertLessEqual(s["start"] + s["dur"] * s["speed"], L + 0.01)
        self.assertEqual(draft.clean({**base, "speed": 9}, clips)["speed"], 1.5)
        for bad in ("nan", float("inf"), float("-inf"), None):
            with self.assertRaises((ValueError, TypeError)):
                draft.clean({**base, "speed": bad}, clips)
        bad = {**self.project["shots"][0], "speed": "nan"}
        self.assertEqual(self.post("/save", self.edit(shots=[bad])).status_code, 400)

    def test_speed_comes_back_and_old_plans_use_normal_speed(self):
        clips = main._state["clips"]
        shots = []
        for i, speed in enumerate((0.5, 0.75, 1.0, 1.25, 1.5)):
            clip = i % len(clips)
            shots.append({"clip": clip, "part": 0, "keep": True, "start": 0.0,
                          "dur": min(0.4, clips[clip].seconds / speed), "speed": speed,
                          "zoom": "none", "amt": 0.0, "focus": [0.5, 0.5]})
        self.assertEqual(self.post("/save", self.edit(shots=shots)).status_code, 200)
        before = self.post("/project").get_json()["shots"]
        self.assertEqual([s["speed"] for s in before], [0.5, 0.75, 1.0, 1.25, 1.5])
        self.open(self.src)
        self.assertEqual(self.project["shots"], before)

        normal = [dict(s, speed=1.0, start=0.0, dur=min(0.4, clips[s["clip"]].seconds)) for s in shots]
        self.assertEqual(self.post("/save", self.edit(shots=normal)).status_code, 200)
        plan_path = f"{self.src}/cuts/plan.json"
        with open(plan_path, encoding="utf-8") as fh:
            plan = json.load(fh)
        for seg in plan["segments"]:
            seg.pop("speed")
        with open(plan_path, "w", encoding="utf-8") as fh:
            json.dump(plan, fh)
        self.open(self.src)
        self.assertEqual([s["speed"] for s in self.project["shots"]], [1.0] * len(normal))

    def test_new_draft_keeps_held_speed(self):
        shots = self.project["shots"][:]
        clip = main._state["clips"][shots[0]["clip"]]
        shots[0].update(lock=True, speed=1.25, start=0.0, dur=min(0.5, clip.seconds / 1.25))
        new = self.post("/draft", self.edit(shots=shots)).get_json()["shots"]
        self.assertEqual(new[0], shots[0])
        self.assertEqual(new[0]["speed"], 1.25)

    def test_another_moment_keeps_speed_and_bounds(self):
        s = {**self.project["shots"][-1], "start": 0.5, "dur": 0.8, "speed": 1.25}
        clip = main._state["clips"][s["clip"]]
        for _ in range(5):
            r = self.post("/moment", s)
            self.assertEqual(r.status_code, 200)
            o = r.get_json()
            self.assertEqual((o["speed"], o["dur"]), (1.25, 0.8))
            self.assertGreaterEqual(o["start"], 0.0)
            self.assertLessEqual(o["start"] + o["dur"] * o["speed"], clip.seconds + 0.01)

    # ------------------------------------------------------------------ reading
    def test_folder_is_read(self):
        self.assertEqual([c.name for c in main._state["clips"]], ["a.mp4", "b 'odd'.mp4", "c.mp4"])
        self.assertEqual([c["n"] for c in self.project["clips"]], [90, 21, 300])
        kept = [s for s in self.project["shots"] if s["keep"]]
        self.assertEqual({s["clip"] for s in kept}, {0, 1, 2})
        self.assertFalse(os.path.exists(f"{self.src}/cuts"))        # looking changes nothing

    def test_preview_frames(self):
        import cv2
        import numpy as np
        for i, c in enumerate(self.project["clips"]):
            raw = self.web.get(f"/index/{i}").data
            sizes = np.frombuffer(raw[:c["n"] * 4], "<u4")
            data = self.web.get(f"/frames/{i}/0").data
            self.assertEqual(len(data), sizes[:self.project["chunk"]].sum())
            img = cv2.imdecode(np.frombuffer(data[:sizes[0]], np.uint8), cv2.IMREAD_COLOR)
            self.assertEqual(img.shape[:2], (c["h"], c["w"]))
            self.assertEqual(self.web.get(f"/thumbs/{i}").mimetype, "image/jpeg")
        self.assertEqual(self.web.get("/frames/0/99").status_code, 404)
        self.assertEqual(self.web.get("/thumbs/9").status_code, 404)

    def test_empty_folder_and_file(self):
        empty = os.path.join(TMP, "empty")
        os.makedirs(empty, exist_ok=True)
        for bad in (empty, f"{self.src}/a.mp4", "/no/such/folder"):
            with self.assertRaises(film.CutsError):
                main.open_folder(bad)

    def test_drop(self):
        sent = []
        window = type("W", (), {"run_js": lambda self, js: sent.append(js)})()
        main._on_drop(window, {"dataTransfer": {"files": [{"name": "clips", "pywebviewFullPath": self.src}]}})
        self.settle()
        self.assertIn('{"total": 4}', sent[0])
        main._on_drop(window, {"dataTransfer": {"files": [{"name": "x"}]}})
        self.assertIn('"error"', sent[1])

    def fresh(self):
        main.reader.stop()
        shutil.rmtree(film.folder_cache(self.src))

    def test_opens_before_the_clips_are_read(self):
        import cv2
        import numpy as np
        self.fresh()
        with unittest.mock.patch.object(reader.Reader, "_run", lambda *a: None):       # nobody reads
            self.open(self.src, read=False)
        self.assertEqual([c["ready"] for c in self.project["clips"]], [False] * 3)
        self.assertTrue(all(s["early"] for s in self.project["shots"]))
        self.assertEqual({s["clip"] for s in self.project["shots"] if s["keep"]}, {0, 1, 2})
        for i, c in enumerate(self.project["clips"]):
            data = self.web.get(f"/keys/{i}").data
            self.assertEqual(len(data), sum(c["keys"]["sizes"]))
            img = cv2.imdecode(np.frombuffer(data[:c["keys"]["sizes"][0]], np.uint8), cv2.IMREAD_COLOR)
            self.assertEqual(img.shape[:2], (c["h"], c["w"]))
            self.assertEqual(self.web.get(f"/thumbs/{i}").status_code, 200)
            self.assertEqual(self.web.get(f"/index/{i}").status_code, 404)
            self.assertEqual(self.web.get(f"/frames/{i}/0").status_code, 404)
        self.assertEqual(self.post("/picks").status_code, 400)
        self.assertEqual(self.post("/draft", self.edit()).status_code, 400)
        self.assertEqual(self.post("/moment", self.project["shots"][-1]).status_code, 200)
        self.assertEqual(self.post("/save", self.edit()).status_code, 200)

    def test_picks_arrive_once_read(self):
        self.fresh()
        self.open(self.src, read=False)
        self.read()
        r = self.post("/reading", {"near": [0], "busy": False, "want": [0, 1, 2]}).get_json()
        self.assertEqual((r["left"], sorted(r["ready"])), (0, ["0", "1", "2"]))
        self.assertEqual([r["ready"][k]["n"] for k in "012"], [90, 21, 300])
        got = self.post("/picks").get_json()
        want = [draft.clean(s, main._state["clips"]) for s in draft.draft(main._state["clips"], got["seed"])[1]]
        self.assertEqual(got["shots"], want)

    def test_reading_waits_while_the_window_is_busy(self):
        self.fresh()
        self.open(self.src, read=False)
        main.reader.steer(near=[], busy=True)
        time.sleep(0.5)
        a = main.reader.left
        time.sleep(1.5)
        self.assertEqual(main.reader.left, a)
        self.assertGreater(a, 0)
        main.reader.steer(near=[2])                                          # what plays next is still read
        for _ in range(200):
            if main._state["clips"][2].ready:
                break
            time.sleep(0.1)
        self.assertTrue(main._state["clips"][2].ready)
        main.reader.steer(busy=False)
        self.read()

    def test_leaving_stops_the_readers(self):
        self.fresh()
        self.open(self.src, read=False)
        time.sleep(0.3)
        helpers = list(main.reader.helpers)
        self.assertTrue(helpers)
        self.post("/stop", {"leave": True})
        for p in helpers:
            self.assertIsNotNone(p.wait(5))
        self.assertEqual(main.reader.left, 0)

    # ------------------------------------------------------------------ picking and editing
    def test_same_seed_same_picks(self):
        clips = main._state["clips"]
        self.assertEqual(draft.draft(clips, 7), draft.draft(clips, 7))
        self.assertNotEqual(draft.draft(clips, 7), draft.draft(clips, 8))

    def test_new_draft_leaves_held_and_removed_alone(self):
        shots = self.project["shots"][::-1]
        shots[0]["lock"], shots[-1]["keep"] = True, False
        new = self.post("/draft", self.edit(shots=shots)).get_json()["shots"]
        self.assertEqual([(s["clip"], s["part"], s["keep"]) for s in new],
                         [(s["clip"], s["part"], s["keep"]) for s in shots])
        self.assertEqual({k: new[0][k] for k in ("start", "dur", "zoom")}, {k: shots[0][k] for k in ("start", "dur", "zoom")})

    def test_another_moment(self):
        s = {**self.project["shots"][-1], "start": 1.0, "dur": 1.5, "speed": 1.0}
        for _ in range(5):
            self.assertGreaterEqual(abs(self.post("/moment", s).get_json()["start"] - 1.0), 0.7)

    def test_edit_comes_back(self):
        shots = self.project["shots"][::-1]
        shots[0].update(start=0.5, dur=1.0, lock=True)
        look = {"sky": 0.5, "contrast": 1.3, "grain": 0.0, "vignette": 0.1}
        self.assertEqual(self.post("/save", self.edit(shots=shots, look=look)).status_code, 200)
        before = self.post("/project").get_json()["shots"]
        self.open(self.src)
        self.assertEqual(self.project["shots"], before)
        for k, v in look.items():
            self.assertAlmostEqual(self.project["look"][k], v, 2)

    # ------------------------------------------------------------------ rendering
    def test_render(self):
        shots = [dict(s, dur=0.5) for s in self.project["shots"] if s["keep"]]
        for n in (1, 2):                                                     # the second doesn't replace the first
            self.assertEqual(self.post("/render", self.edit(shots=shots)).status_code, 200)
            self.assertEqual(self.post("/render", self.edit(shots=shots)).status_code, 400)
            s = self.settle()
            self.assertIsNone(s["error"])
            self.assertEqual(os.path.basename(s["file"]), f"reel-{n}.mp4")
        v, = frames_of(s["file"])                                            # one stream: no sound
        self.assertEqual((v["width"], v["height"], int(v["nb_read_frames"])), (1080, 1920, 15 * len(shots)))

    def test_render_without_the_chip(self):
        with unittest.mock.patch.dict(os.environ, {"CUTS_NO_CHIP": "1"}):
            self.assertFalse(render.chip_writes(26))
            self.post("/render", self.edit(shots=[dict(self.project["shots"][0], dur=0.5, keep=True)]))
            s = self.settle()
        self.assertIsNone(s["error"])
        self.assertEqual(int(frames_of(s["file"])[0]["nb_read_frames"]), 15)

    def test_stopped_render_leaves_nothing(self):
        slow = [dict(self.project["shots"][0], start=0.0, dur=5.0, speed=0.5, keep=True)] * 4
        self.post("/render", self.edit(shots=slow))
        time.sleep(1.5)
        t = time.time()
        self.post("/stop")
        self.assertLess(time.time() - t, 3)
        self.assertEqual(self.settle()["error"], "stopped")
        self.assertEqual(os.listdir(f"{self.src}/cuts"), [])
        self.assertFalse([t for t in threading.enumerate() if t.name.startswith("ThreadPool")])

    def test_render_retimes_all_speeds(self):
        base = dict(self.project["shots"][0], clip=0, part=0, keep=True, lock=False, early=False,
                    start=0.0, zoom="none", amt=0.0, focus=[0.5, 0.5])
        span = 0.2
        shots = [dict(base, speed=speed, dur=round(span / speed, 4))
                 for speed in (0.5, 0.75, 1.0, 1.25, 1.5)]
        self.assertEqual(self.post("/render", self.edit(shots=shots)).status_code, 200)
        s = self.settle()
        self.assertIsNone(s["error"])
        streams = frames_of(s["file"])
        self.assertEqual(len(streams), 1)                                    # no sound stream
        v = streams[0]
        self.assertEqual((v["codec_type"], v["width"], v["height"]), ("video", 1080, 1920))
        expected = sum(max(1, int(round(x["dur"] * 30))) for x in shots)
        self.assertEqual(int(v["nb_read_frames"]), expected)
        times = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                                         "frame=best_effort_timestamp_time", "-of", "csv=p=0", s["file"]],
                                        text=True).split()
        times = [float(t.strip(",")) for t in times]
        self.assertEqual(len(times), expected)
        for a, b in zip(times, times[1:]):
            self.assertAlmostEqual(b - a, 1 / 30, 3)

    def test_stabilizer_receives_retimed_frames(self):
        clip = main._state["clips"][0]
        st = dict(render.SETTINGS)
        for speed, n in ((0.5, 12), (1.25, 5), (1.5, 4)):
            s = {"start": 0.0, "dur": n / 30, "speed": speed, "focus": [0.5, 0.5]}
            res, levels = render.prep(s, clip, st, n)
            self.assertIsNotNone(res)
            self.assertEqual(res.matrices.shape, (n, 3, 3))
            self.assertEqual(res.diagnostics["frames"], n)
            self.assertGreaterEqual(res.crop_factor, 1.0)
            self.assertTrue(all(isinstance(w, str) for w in res.diagnostics["warnings"]))
        off, levels = render.prep({"start": 0.0, "dur": 4 / 30, "speed": 1.5, "focus": [0.5, 0.5]},
                                  clip, dict(st, stab="off"), 4)
        self.assertIsNone(off)

    def test_joined_shots_keep_their_length_and_order(self):
        import cv2
        shots = [dict(self.project["shots"][0], clip=0, start=0.0, dur=d, speed=1.0, keep=True) for d in (0.4, 0.8, 0.3)]
        self.post("/render", self.edit(shots=shots))
        out = self.settle()["file"]
        times = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                                         "frame=best_effort_timestamp_time", "-of", "csv=p=0", out], text=True).split()
        times = [float(t.strip(",")) for t in times]
        self.assertEqual(len(times), 45)
        for a, b in zip(times, times[1:]):
            self.assertAlmostEqual(b - a, 1 / 30, 3)
        v = cv2.VideoCapture(out)
        self.assertLess(v.read()[1].mean(), 12)              # fades in from black

    def test_frames_follow_speed(self):
        import numpy as np
        path = os.path.join(TMP, "numbered.mp4")
        if not os.path.exists(path):
            make_numbered(path)

        def means(start, dur, speed, slowmo="flow", src_fps=30):
            raw = b"".join(film.read_frames(path, start, dur, 64, 64, 30, "gray", speed=speed,
                                            slowmo=slowmo, src_fps=src_fps))
            return np.frombuffer(raw, np.uint8).reshape(-1, 64 * 64).mean(1)

        ref = means(0.0, 0.5, 1.0)
        self.assertEqual(len(ref), 15)
        expected = {0.5: 30, 0.75: 20, 1.0: 15, 1.25: 12, 1.5: 10}
        for speed, n in expected.items():
            got = means(0.0, 0.5, speed, "dup" if speed < 1 else "flow")
            self.assertGreaterEqual(len(got), n, speed)
            idx = [int(np.argmin(np.abs(ref - v))) for v in got[:n]]
            self.assertEqual(idx[0], 0, speed)
            self.assertTrue(all(a <= b for a, b in zip(idx, idx[1:])), (speed, idx))
            if speed == 1.0:
                self.assertEqual(idx, list(range(15)))
            elif speed > 1.0:
                self.assertTrue(all(a < b for a, b in zip(idx, idx[1:])), (speed, idx))
            else:
                self.assertGreater(len(set(idx)), 1, speed)

        inside = means(0.2, 0.2, 1.5)
        self.assertGreaterEqual(len(inside), 4)
        idx = [int(np.argmin(np.abs(ref - v))) for v in inside[:4]]
        self.assertTrue(all(5 <= i <= 12 for i in idx), idx)
        self.assertTrue(all(a < b for a, b in zip(idx, idx[1:])), idx)

    def test_flow_slowmo_reaches_the_end_without_freezing(self):
        import numpy as np
        path = os.path.join(TMP, "numbered.mp4")
        if not os.path.exists(path):
            make_numbered(path)
        for speed, n in ((0.5, 30), (0.75, 20)):
            raw = b"".join(film.read_frames(path, 0.0, 0.5, 64, 64, 30, "gray", speed=speed,
                                            slowmo="flow", src_fps=30))
            frames = np.frombuffer(raw, np.uint8).reshape(-1, 64 * 64).mean(1)
            self.assertGreaterEqual(len(frames), n, speed)
            tail = frames[n - 6:n]
            self.assertGreater(float(np.ptp(tail)), 0.5, (speed, tail))   # no frozen padding inside the shot

    def test_speed_retiming_handles_other_source_rates(self):
        import numpy as np
        for fps in (24, 60):
            path = os.path.join(TMP, f"numbered-{fps}.mp4")
            if not os.path.exists(path):
                make_numbered(path, fps=fps)
            for speed, n in ((0.5, 30), (1.5, 10)):
                raw = b"".join(film.read_frames(path, 0.0, 0.5, 64, 64, 30, "gray", speed=speed,
                                                slowmo="flow", src_fps=fps))
                frames = np.frombuffer(raw, np.uint8).reshape(-1, 64 * 64).mean(1)
                self.assertGreaterEqual(len(frames), n, (fps, speed))
                self.assertGreater(len(set(frames[:n])), 1, (fps, speed))

    def test_copies_of_removed_clips_are_cleaned(self):
        cache = film.folder_cache(self.src)
        open(f"{cache}/old.mjpg", "w").close()
        self.open(self.src)
        self.assertFalse(os.path.exists(f"{cache}/old.mjpg"))
        self.assertEqual(len(os.listdir(cache)), 7 * 3)


if __name__ == "__main__":
    unittest.main()
