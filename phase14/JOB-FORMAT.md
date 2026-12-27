# The job folder: how a video is handed to CreatorOS (format 1)

Claude chooses, writes and checks. CreatorOS makes. One folder carries everything across:

```
phase0/episodes/_jobs/<slug>/
  pictures/      rule cards, drawn cards, cut-outs for thumbnails (PNG or JPG, plain names)
  voice/         optional: lines already voiced (<key>.wav and <key>.json). CreatorOS adds the ones it buys. Never remove any
  review.json    the stand-in's GO on the script (gate "script"), naming the script's fingerprint
  job.json       written LAST, in one step: write job.json.part, then rename it
  status.json    written by CreatorOS only: where the job stands, and why
```

`<slug>` is the slot's slug in plan.json: small letters, digits, dashes.

**Before handing over**, in the cloud workspace with the repo cloned:
`python -m creatoros.maker check FOLDER --clips-elsewhere` lists everything that is wrong, the number of characters to voice, and the script's
fingerprint for review.json. Add `--script-not-judged` before the stand-in has looked. Without `--clips-elsewhere` it also checks that every clip is there.

**To change a job** later, write the whole new job.json the same way. CreatorOS sees it, buys only lines whose words changed, and paints only what the
change shows in. A line that gets longer or shorter moves everything after it, so what follows is painted again.

## Top level
| Key | What |
|---|---|
| `format` | 1 |
| `slug`, `channel`, `slot`, `title` | as in plan.json. `slot` with its time zone. `title` is the YouTube title, up to 100 characters |
| `voice` | `{"voice": "...", "tempo": 0.955, "gap": 0.36}`. The voice must be the channel's (creatoros/maker/places.py). So must the tempo, if it is given. Tempo and gap may be left out |
| `look` | optional colours over the channel's own: accent, second, paper, ground, highlight, edge; and `counter` for running counts |
| `music_db`, `card_seconds` | optional; the channel's own are used otherwise |
| `crop` | optional, by clip: `[left, top, size]` as shares, to crop a logo away. Never to dodge Content ID |
| `credit`, `notice` | Kenji only: the small line under each clip, and the label of the first 9 seconds |
| `note` | optional, free text, not used |
| `lines` | the video, in order |
| `thumbnails` | one to three, the first with the role `Upload` |
| `post` | what goes into the post pack |

## Lines
Every line has an `id` (up to 12 letters, digits or _, used once) and is one of:

**Spoken** `{"id": "h1", "say": "...", "shots": [...], "spare": [...], "hold": 0.3}`
- A shot is `{"clip": "<YouTube id>", "from": 12.4, "to": 15.0}`: a piece that lies inside ONE shot of the clip, in seconds. CreatorOS chooses the exact
  frames inside it. Or `{"picture": "rule1.png"}`.
- `"on": "and Doakes"`: the shot starts when these words are said. Shots without it share the time.
- `spare`: more shots of the same kind, used in order when the voice ran longer. Give every line at least one fifth more than it needs.
- Optional on a shot: `seconds` (exact length), `freeze` (hold the last 0 to 12 frames), `push` (in, out, none), `lift: false` (do not brighten).
- `hold`: extra silence after the line.

**Show line** `{"id": "k1", "show": {"clip": "...", "ranges": [[1664.4, 1666.3]], "freeze": 0}, "captions": [["You're the Bay Harbor Butcher.", 0.0, 1.5]]}`
- Captions are phrases with seconds from the start of the line, read from the real clip. Required.
- `mute`: `[[0.72, 0.98]]` silences a stretch. `shots`: other pictures over the show's own sound.

**Card** `{"id": "X1", "card": {"label": "Exhibit 1", "title": "The doughnuts"}}` starts a chapter. `seconds` is optional, 0 makes no card on screen.

**Picture** `{"id": "r1", "picture": "rule1.png", "seconds": 1.6}` a drawn card on its own (not for Kenji).

Labels on any line: `look` (full, framed), `trans` (auto, cut, slide, slide_left, zoom, sweep), `tag` ("NAME/what they are@0.2-2.5"), `tag_side`, `place`
("SEASON 2@0.2-2.4"), `banner` ("red:THE THEORY@0-9", red, blue, plain or a colour), `pop` and `pop_at`, `quiet: 1`, `count`, `count_show`, `board: 0`. They work as described at the top of
creatoros/production/finish.py.

## Kenji Rambles: scenes instead of shots
Spoken and show lines carry `scenes`; a card may. Show lines keep `show` (for the sound) and `captions`.

`{"on": "and he's right", "background": "blur", "sweep": false, "elements": [...]}`
- The first scene starts with the line; later ones need `on` (words) or `after` (seconds). Background: ink, orange, red, blur.
- An element is one of: `clip` (with `from`, `to`, `width`, `tag`, `tag_at`, `box`: [top, bottom] shares), `text` (`*words*` in the highlight colour, `/` for a new
  line; `size`, `width`, `colour`, `highlight`, `font`: marker, hand, block; `align`), `label`, `icon` (a Phosphor name such as skull), `stamp`, `panel` [width, height], `picture` (`height`).
- All take `x`, `y` (on 1920 by 1080), `turn` in degrees, and `on` or `after`.
- `hud` and `score` on a line set the small labels at the bottom left and right until the next one. `music` on a card: main, main2, dark, soft, soft2, none.

## Thumbnails (1280 by 720)
`{"role": "Upload", "file": "THUMB_A_who_got_him.jpg", "ground": {...}, "layers": [...]}`
- Ground: `{"colour": "#FFFFFF"}`, `{"glow": ["#DE2222", "#960C10"]}` or `{"image": {...}}`.
- An image is `{"clip": "...", "at": 812.5}` or `{"picture": "dexter_cutout.png"}`, with `crop` [left, top, right, bottom] on a 1920 wide still, `bright`, `contrast`, `colour`, `sharpen`.
- Layers, painted in order: `image` (with `height`, `x`, `y`, `outline`, `shadow`, `fade`: [all colour at, all picture at, colour], `shape`: corners, `turn`), `box`, `line`,
  `text` (`size`, `x`, `y`, `fill`, `edge`, `edge_width`, `font`: inter, block, marker; `from`: left, middle, left middle; `turn`).
- **A cut-out person is made by Claude** as a PNG with a clear background and put in `pictures/`. CreatorOS holds no model that could cut one out.

## Post pack
`{"description": "...{chapters}...", "tags": [...], "settings": [...], "pinned": "...", "before": "...", "opening": "name of the 0:00 chapter", "chapters": {"X1": "another name"}}`
`{chapters}` stands where the times go. They are read from the video's own cards. Start settings with "Film & Animation. Not made for kids. Altered content: No"; that line is used when settings are left out.

## What CreatorOS answers (status.json)
| `state` | Meaning | Who acts |
|---|---|---|
| refused | `reasons` says what is wrong, line by line | Claude: hand over a better job.json |
| queued, making | in line, or being made (`percent`, `stage_label`) | nobody |
| held | the owner paused or stopped it, or the channel has no template of its own (`why`) | the owner |
| waiting | tries again by itself (`why`) | nobody |
| needs_you | needs the owner (`why`): the voice permission, or a possible second charge | the owner |
| failed | with `needs_claude`: the job cannot be made as it is (`why`), for example a line without enough pictures. The voice is kept | Claude, else the owner's Try again |
| delivered | the video, thumbnails and POST-PACK.md are in episodes/<slug>/ with CHECK.json | Claude's stand-in |

`episodes/<slug>/CHECK.json` names the file, its SHA-256, and `look_at`: places the code found that a person has to look at. The stand-in writes `review.json` there with the
gates `cut` and `package`, both naming that SHA-256. Only then the Morning page calls the video ready.

An example that passes the check is made by `tests/test_maker.py` (`a_job`).
