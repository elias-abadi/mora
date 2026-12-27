# The mora film

![The mora film: typing, completing, correcting, how mora decides, the measurements and privacy.](../media/film.webp)

**[Download it with sound](https://github.com/elias-abadi/mora/raw/main/docs/media/mora-film.mp4)** (MP4, 1080p60, 5 MB)

## How it is made

One minute, drawn entirely in code. `film.js` is a function of time: `draw(t)` paints the
frame at second `t` on a canvas. Open `film.html` in a browser to watch it without sound.

What mora does in the film is a recording, not an imitation. `record.py` types the
sentences into the engine key by key and writes every correction and suggestion to
`trace.js`. The film plays that file back. The percentages for *faster* and *father* are
the decoder's posteriors before and after the word *than*, measured with an empty profile
and the same in 1.0.0 and on main. Timing and animation are staged.

Rebuild it (Windows, Python with NumPy, Node 22+, Chrome, ffmpeg), from this folder:

```powershell
python record.py
node render.mjs video film.mp4 60 6   # lossless parts, listed in film.mp4.txt
node render.mjs stills stills 4.2     # single frames; also writes events.json
python audio.py                       # soundtrack, timed to events.json
ffmpeg -f concat -safe 0 -i film.mp4.txt -i audio.wav -af volume=-2.5dB -vf "scale=in_color_matrix=bt601:out_color_matrix=bt709,format=yuv420p" -c:v libx264 -crf 17 -colorspace bt709 -c:a aac mora-film.mp4
```
