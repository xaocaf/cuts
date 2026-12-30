# cuts

<img src="gui/assets/logo.svg" width="56" alt="cuts">

desktop editor for black and white reels. pick or drop a folder of clips.

## what it does

- keeps the sharpest, steadiest part of every clip, short clips are slowed down
- crops to 9:16 and adds one slow zoom per shot
- takes the hand out of every shot, without showing edges
- black and white, contrast, grain, dark edges, a short fade at both ends
- writes a silent 1080x1920 mp4

everything stays on your computer. your clips are never changed: reels and the edit (`plan.json`) go to a `cuts`
folder next to them, small preview copies go to the system cache (last 4 folders).

## stabilization

```mermaid
flowchart LR
    a[follow points<br>on the background] --> b[camera motion]
    b --> c[calm path:<br>hold, pan, ease]
    c --> d[one small crop<br>per shot]
    d --> e[smooth shot]
```

- **background first.** points are spread over the whole frame, so someone walking through is less likely to be
  taken for the camera.
- **a plan b.** if tracking points fails, it tries in order:

```mermaid
flowchart LR
    p[points] -.fails.-> f[dense flow] -.fails.-> o[feature matching] -.fails.-> w[whole frame] -.fails.-> k[coast]
```

- **a calm path.** an optimizer prefers holding still, panning evenly and easing into turns. a gentler gaussian
  path is used instead only when it is clearly steadier.
- **no edges.** every frame must stay inside the clip. one crop per shot, at most 1.2x by default.
- **check the log.** `tracking lost for N frames` means that shot is worth watching by eye.

it can't remove motion blur, and dark shots or large moving subjects can still fool it. the code is in
[`stabilizer/stabilizer.py`](stabilizer/stabilizer.py).

## editing

- drag the strip to move through the reel, click a shot to select it
- pull its edges to trim, drag it to move it, use the trash to remove it
- the strip opens after a quick look at each clip. the rest is read in the background, then the real picks replace
  every shot you haven't touched. new draft works once that is done
- the other icons change the zoom, cycle the speed, find another moment of the clip, or hold the shot when you make a new draft
- each shot has its own speed: click the speedometer or press `v` to cycle `1x → 0.75x → 0.5x → 1.25x → 1.5x → 1x`.
  slow motion uses motion interpolation in the rendered reel, faster speeds sample frames; the preview stays immediate
- `s` still switches between the strip and the sheet
- every action has a key: press `?` or click the question mark to see them all

## run

needs python 3.12+ and [ffmpeg](https://ffmpeg.org).

```
python setup.py
source env/bin/activate
python main.py
```

## test

```
python test.py
```

## how it works

a python app: a native window over a local flask server, with the reel drawn in webgl. clips are read in the
background so the window stays smooth. opencv measures the shots, numpy and scipy steady them, ffmpeg reads and
writes the video.

| file | about |
|---|---|
| [`lib/film.py`](lib/film.py) | probes each clip and reads keyframes for the preview |
| [`lib/draft.py`](lib/draft.py) | picks the moment, length and zoom of every shot |
| [`lib/render.py`](lib/render.py) | stabilizes, grades and writes the reel, on the graphics chip when it can |
| [`lib/reader.py`](lib/reader.py) | reads the clips in the background |
| [`stabilizer/stabilizer.py`](stabilizer/stabilizer.py) | measures the camera's motion and plans a smooth path |

## license

MIT, see [`LICENSE`](LICENSE). use it, change it, share it. the typefaces are Fraunces, Inter and Big
Shoulders, all under the OFL (see [`gui/assets/fonts`](gui/assets/fonts)).

## author

[@xaocaf](https://xaocaf.github.io)