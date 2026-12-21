"""Clip recorder: plays official YouTube uploads in a normal browser and records the player, like a viewer
screen-recording. Runs in Docker on Hamdan's PC. Lives OUTSIDE CreatorOS and holds no YouTube credentials.

    python record.py /work/queue.txt /work/out            # one pass over the queue
    python record.py --watch /work/queue.txt /work/out    # keep watching the queue (what RECORD-CLIPS.cmd runs)

Queue lines:  <youtube url> | <folder under out>      (lines starting with # are ignored)

Rules it keeps:
- no sign-in, no cookies, no proxy: an anonymous viewer on Hamdan's own connection;
- if YouTube shows a bot check, a sign-in wall or any other gate, it stops the whole run and never retries or solves it;
- one video at a time, played in real time, with a pause between videos;
- adverts are never recorded: recording pauses while an advert plays.
"""
from __future__ import annotations

import base64
import datetime as dt
import pathlib
import re
import subprocess
import sys
import time

from playwright.sync_api import sync_playwright

PAUSE_BETWEEN = 90          # seconds between videos
GATE_BACKOFF_HOURS = 24     # after a YouTube check, do nothing for this long (no retries, no workaround)
MAX_MINUTES = 20            # longest video it will record
GATE = re.compile(r"(confirm you.?re not a bot|sign in to confirm|unusual traffic|verify (that )?you|captcha|"
                  r"sign in to watch|age-restricted|video unavailable|this video is private)", re.I)

RECORDER_JS = r"""
async () => {
  const v = document.querySelector('video');
  const player = document.getElementById('movie_player');
  const adOn = () => !!(player && player.classList.contains('ad-showing'));
  // wait out any pre-roll advert
  for (let i = 0; i < 240 && adOn(); i++) await new Promise(r => setTimeout(r, 500));
  if (player && player.setPlaybackQualityRange) { try { player.setPlaybackQualityRange('hd1080', 'hd1080'); } catch (e) {} }
  v.currentTime = 0; v.muted = false; v.volume = 1;
  await v.play();
  await new Promise(r => setTimeout(r, 400));
  const stream = v.captureStream();
  const types = ['video/webm;codecs=vp9,opus', 'video/webm;codecs=vp8,opus', 'video/webm'];
  const mime = types.find(t => MediaRecorder.isTypeSupported(t));
  const rec = new MediaRecorder(stream, {mimeType: mime, videoBitsPerSecond: 12000000, audioBitsPerSecond: 192000});
  window.__chunks = 0;
  rec.ondataavailable = async e => {
    if (!e.data.size) return;
    const b = new Uint8Array(await e.data.arrayBuffer());
    let s = ''; for (let i = 0; i < b.length; i += 32768) s += String.fromCharCode.apply(null, b.subarray(i, i + 32768));
    await window.__save(btoa(s)); window.__chunks++;
  };
  const done = new Promise(r => { rec.onstop = r; });
  rec.start(1000);
  const watch = setInterval(() => {
    if (adOn() && rec.state === 'recording') rec.pause();
    else if (!adOn() && rec.state === 'paused') rec.resume();
  }, 200);
  await new Promise(r => { v.addEventListener('ended', r, {once: true}); setTimeout(r, %MAXMS%); });
  clearInterval(watch);
  rec.stop(); await done;
  await new Promise(r => setTimeout(r, 1500));
  return {mime, width: v.videoWidth, height: v.videoHeight, duration: v.duration, chunks: window.__chunks};
}
""".replace("%MAXMS%", str(MAX_MINUTES * 60 * 1000))


def log(out: pathlib.Path, msg: str) -> None:
    line = f"{dt.datetime.now().isoformat(timespec='seconds')} {msg}"
    print(line, flush=True)
    with open(out / "recorder-log.txt", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def gate_text(page) -> str | None:
    """Text of a YouTube gate (bot check, sign-in wall, unavailable), or None."""
    for sel in (".ytp-error", "#reason", "yt-playability-error-supported-renderers", "#error-screen", "body"):
        try:
            el = page.query_selector(sel)
            t = el.inner_text() if el else ""
        except Exception:
            t = ""
        m = GATE.search(t or "")
        if m and (sel != "body" or not page.query_selector("video")):
            return m.group(0)
    return None


def record_one(page, url: str, dest: pathlib.Path, out: pathlib.Path) -> str:
    vid = re.search(r"(?:v=|youtu\.be/|shorts/)([\w-]{11})", url)
    if not vid:
        return "bad-url"
    vid = vid.group(1)
    final = dest / f"{vid}.mp4"
    if final.exists():
        return "already-have"
    page.goto(f"https://www.youtube.com/watch?v={vid}", wait_until="domcontentloaded", timeout=60000)
    for _ in range(40):                       # up to 20 s for the player or a gate
        g = gate_text(page)
        if g:
            return f"GATE: {g}"
        if page.query_selector("video"):
            break
        page.wait_for_timeout(500)
    else:
        return "GATE: no player appeared"
    try:                                      # cookie/consent dialog, if shown, declined
        b = page.query_selector("button[aria-label*='Reject']")
        if b:
            b.click()
    except Exception:
        pass
    webm = dest / f"{vid}.webm.part"
    webm.write_bytes(b"")

    def save(b64: str) -> None:
        with open(webm, "ab") as f:
            f.write(base64.b64decode(b64))

    page.expose_function("__save", save)
    info = page.evaluate(RECORDER_JS)
    g = gate_text(page)
    if g:
        webm.unlink(missing_ok=True)
        return f"GATE: {g}"
    if webm.stat().st_size < 50_000:
        webm.unlink(missing_ok=True)
        return f"FAIL: nothing recorded ({info})"
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(webm), "-c:v", "libx264", "-preset", "veryfast",
                        "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
                        str(final)], capture_output=True, text=True)
    webm.unlink(missing_ok=True)
    if r.returncode != 0:
        return f"FAIL: convert {r.stderr[-200:]}"
    return f"OK {info['width']}x{info['height']} {info['duration']:.0f}s"


def pending(queue: str) -> list[str]:
    try:
        return [l.strip() for l in open(queue, encoding="utf-8") if l.strip() and not l.lstrip().startswith("#")]
    except FileNotFoundError:
        return []


def take(queue: str, line: str, out: pathlib.Path, status: str) -> None:
    """Move a finished line out of the queue into queue-done.txt (or queue-failed.txt)."""
    keep = [l for l in open(queue, encoding="utf-8").read().splitlines() if l.strip() != line]
    open(queue, "w", encoding="utf-8").write("\n".join(keep) + ("\n" if keep else ""))
    name = "queue-done.txt" if status.startswith(("OK", "already")) else "queue-failed.txt"
    with open(out / name, "a", encoding="utf-8") as f:
        f.write(f"{line}   # {status}\n")


def main(queue: str, outdir: str, watch: bool = False) -> int:
    out = pathlib.Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    if watch:
        log(out, "watching the queue (close the window or run STOP-RECORDER.cmd to stop)")
        while True:
            if pending(queue):
                code = main(queue, outdir)
                if code == 3:
                    log(out, f"waiting {GATE_BACKOFF_HOURS} h before looking at the queue again")
                    time.sleep(GATE_BACKOFF_HOURS * 3600)
            time.sleep(60)
    lines = pending(queue)
    log(out, f"start: {len(lines)} video(s)")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False, args=["--autoplay-policy=no-user-gesture-required"])
        done = 0
        for i, line in enumerate(lines):
            url, _, folder = (x.strip() for x in line.partition("|"))
            dest = out / (folder or "misc")
            dest.mkdir(parents=True, exist_ok=True)
            ctx = browser.new_context(viewport={"width": 1920, "height": 1080}, locale="en-AU")
            page = ctx.new_page()
            try:
                status = record_one(page, url, dest, out)
            except Exception as e:
                status = f"FAIL: {type(e).__name__}: {str(e)[:200]}"
            finally:
                ctx.close()
            log(out, f"{status} {url}")
            if not status.startswith("GATE"):
                take(queue, line, out, status)
            if status.startswith("GATE"):
                log(out, "stopped: YouTube put up a check. Not retrying or getting around it. Try again another day.")
                return 3
            if status.startswith("OK"):
                done += 1
            if i < len(lines) - 1 and not status.startswith("already"):
                time.sleep(PAUSE_BETWEEN)
        browser.close()
    log(out, f"finished: {done} recorded")
    return 0


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--watch"]
    if len(args) != 2:
        sys.exit(__doc__)
    sys.exit(main(args[0], args[1], watch="--watch" in sys.argv))
