"""Footage uploads from the owner's PC (Phase 1, requirement 11).

The PC tool (tools/pc_upload.py) hashes the file, opens a session, sends numbered parts and
asks for completion. Each part is checked against its own SHA-256 on arrival and kept in a
staging folder; asking again for a session's state lists the parts already received, so an
interrupted upload resumes where it stopped. On completion the parts are joined, the whole is
checked against the declared SHA-256 and size, the content is checked to really be the media
type its name claims (ffprobe), and only then is it stored and recorded as footage of one
channel.

This is for footage the owner already has the right to use. Each upload carries the owner's
statement to that effect. Nothing here downloads from YouTube or any other platform.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import uuid

from . import audit, auth, notifications, storage
from .identity import ROLE_RANK

PART_SIZE = 8 * 1024 * 1024
MAX_SIZE = 50 * 1024 ** 3
# What each extension must turn out to be, by its first bytes and by ffprobe's format name.
FORMATS = {
    ".mp4": ("mp4", {"mov,mp4,m4a,3gp,3g2,mj2"}), ".m4v": ("mp4", {"mov,mp4,m4a,3gp,3g2,mj2"}),
    ".mov": ("mp4", {"mov,mp4,m4a,3gp,3g2,mj2"}), ".mkv": ("ebml", {"matroska,webm"}),
    ".webm": ("ebml", {"matroska,webm"}), ".wav": ("wav", {"wav"}), ".mp3": ("mp3", {"mp3"}),
    ".m4a": ("mp4", {"mov,mp4,m4a,3gp,3g2,mj2"}), ".flac": ("flac", {"flac"}),
    ".png": ("png", {"png_pipe"}), ".jpg": ("jpeg", {"jpeg_pipe"}), ".jpeg": ("jpeg", {"jpeg_pipe"}),
}


class UploadError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _sniff(head: bytes) -> str | None:
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return "mp4"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "ebml"
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return "wav"
    if head.startswith(b"ID3") or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0):
        return "mp3"
    if head.startswith(b"fLaC"):
        return "flac"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    return None


def probe(path: pathlib.Path) -> dict | None:
    """What ffprobe makes of the file, or None if it cannot read it."""
    if not shutil.which("ffprobe"):
        return {"unchecked": "ffprobe not installed"}
    r = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
                       capture_output=True, timeout=120)
    if r.returncode != 0:
        return None
    info = json.loads(r.stdout or b"{}")
    fmt = info.get("format", {})
    streams = [{k: s.get(k) for k in ("codec_type", "codec_name", "width", "height", "duration", "sample_rate")}
               for s in info.get("streams", [])]
    if any(st["codec_type"] in ("video", "audio") for st in streams):
        # The header can look fine on a cut-off file. Read every packet's time (no decoding, so it is
        # quick): a damaged file makes ffprobe complain, and a cut-off one ends well before its stated length.
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(path)],
                           capture_output=True, timeout=600, text=True)
        times = [float(t) for t in (ln.strip().rstrip(",") for ln in r.stdout.splitlines()) if t.replace(".", "", 1).isdigit()]
        stated = float(fmt.get("duration") or 0)
        if r.returncode != 0 or r.stderr.strip() or not times or (stated and max(times) < stated - max(1.0, 0.02 * stated)):
            return None
    return {"format": fmt.get("format_name"), "duration": fmt.get("duration"), "streams": streams}


class Uploads:
    def __init__(self, store, staging: str | os.PathLike, part_size: int = PART_SIZE):
        self.store, self.staging, self.part_size = store, pathlib.Path(staging), part_size
        self.staging.mkdir(parents=True, exist_ok=True)

    def _dir(self, sid) -> pathlib.Path:
        return self.staging / str(sid)

    def start(self, conn, *, user: dict, channel_id, filename: str, size: int, sha256: str,
              rights_statement: str) -> dict:
        """Open (or reopen) a session. Runs inside db.tenant()."""
        if ROLE_RANK.get(user["role"], 0) < ROLE_RANK["editor"]:
            raise UploadError("uploading needs the editor role", 403)
        if not auth.may_reach_channel(conn, user["user_id"], channel_id):
            raise UploadError("no such channel", 404)
        name = pathlib.PurePath(filename).name
        ext = pathlib.PurePath(name).suffix.lower()
        if ext not in FORMATS:
            raise UploadError(f"{ext or 'files without an extension'} is not an accepted footage format", 415)
        if not 0 < size <= MAX_SIZE:
            raise UploadError("file is empty or larger than 50 GB")
        sha256 = storage.check_hash(sha256)
        if len(rights_statement.strip()) < 10:
            raise UploadError("say why you may use this footage (for example: 'my own recording')")
        had = conn.execute("select id from footage where channel_id = %s and sha256 = %s", (channel_id, sha256)).fetchone()
        if had:
            return {"duplicate": True, "footage_id": str(had["id"])}
        if storage.known(conn, sha256) and self.store.exists(conn.execute("select app_workspace() ws").fetchone()["ws"],
                                                             sha256):
            # Already stored for another channel: record it for this one without sending it again.
            fid = self._record(conn, user, channel_id, sha256, name, size, ext, rights_statement, media={"reused": True})
            return {"duplicate": True, "footage_id": str(fid)}
        row = conn.execute("select id, part_size, parts_total from upload_session where channel_id = %s and sha256 = %s"
                           " and status = 'open' and expires_at > now()", (channel_id, sha256)).fetchone()
        if row is None:
            parts = -(-size // self.part_size)
            row = conn.execute(
                "insert into upload_session (workspace_id, channel_id, user_id, filename, size_bytes, sha256, part_size,"
                " parts_total, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, 'person', %s)"
                " returning id, part_size, parts_total",
                (channel_id, user["user_id"], name, size, sha256, self.part_size, parts, str(user["user_id"]))).fetchone()
        return {"duplicate": False, "session_id": str(row["id"]), "part_size": row["part_size"],
                "parts_total": row["parts_total"], "received": self._received(conn, row["id"])}

    def _session(self, conn, sid, open_only=True):
        try:
            sid = str(uuid.UUID(str(sid)))
        except ValueError:
            raise UploadError("no such upload", 404)
        row = conn.execute("select * from upload_session where id = %s", (sid,)).fetchone()
        if row is None:
            raise UploadError("no such upload", 404)
        if open_only and row["status"] != "open":
            raise UploadError(f"upload is {row['status']}", 409)
        return row

    def _received(self, conn, sid) -> list[int]:
        return [r["n"] for r in conn.execute("select n from upload_part where session_id = %s order by n", (sid,))]

    def state(self, conn, sid) -> dict:
        s = self._session(conn, sid, open_only=False)
        return {"session_id": str(s["id"]), "status": s["status"], "parts_total": s["parts_total"],
                "part_size": s["part_size"], "received": self._received(conn, sid), "error": s["error"]}

    def put_part(self, conn, sid, n: int, data: bytes, part_sha: str) -> None:
        s = self._session(conn, sid)
        if not 0 <= n < s["parts_total"]:
            raise UploadError("part number out of range")
        expected = s["part_size"] if n < s["parts_total"] - 1 else s["size_bytes"] - s["part_size"] * (s["parts_total"] - 1)
        if len(data) != expected:
            raise UploadError(f"part {n} should be {expected} bytes, got {len(data)}")
        actual = hashlib.sha256(data).hexdigest()
        if actual != storage.check_hash(part_sha):
            raise UploadError(f"part {n} arrived damaged (hash mismatch); send it again")
        old = conn.execute("select sha256 from upload_part where session_id = %s and n = %s", (sid, n)).fetchone()
        if old:
            if old["sha256"] != actual:
                raise UploadError(f"part {n} was already received with different content", 409)
            return  # a repeat of a part already held: nothing to do
        d = self._dir(sid)
        d.mkdir(exist_ok=True)
        tmp = d / f"{n:06d}.part.tmp"
        tmp.write_bytes(data)
        os.replace(tmp, d / f"{n:06d}.part")
        conn.execute("insert into upload_part (workspace_id, session_id, n, size_bytes, sha256, author_kind, author_ref)"
                     " values (app_workspace(), %s, %s, %s, %s, 'step', 'uploads')", (sid, n, len(data), actual))

    def complete(self, conn, sid, *, user: dict, rights_statement: str) -> dict:
        s = self._session(conn, sid)
        missing = sorted(set(range(s["parts_total"])) - set(self._received(conn, sid)))
        if missing:
            raise UploadError(f"{len(missing)} parts still missing, first {missing[0]}", 409)
        d = self._dir(sid)
        joined = d / "joined"
        h, size = hashlib.sha256(), 0
        with open(joined, "wb") as out:
            for n in range(s["parts_total"]):
                chunk = (d / f"{n:06d}.part").read_bytes()
                h.update(chunk)
                size += len(chunk)
                out.write(chunk)
        try:
            if h.hexdigest() != s["sha256"] or size != s["size_bytes"]:
                raise UploadError("the joined file does not match the declared hash and size")
            ext = pathlib.PurePath(s["filename"]).suffix.lower()
            magic, ff_names = FORMATS[ext]
            with open(joined, "rb") as f:
                if _sniff(f.read(64)) != magic:
                    raise UploadError(f"the file is not really {ext}", 415)
            media = probe(joined)
            if media is None or ("format" in media and media["format"] not in ff_names):
                raise UploadError(f"the file could not be read as {ext}; it may be damaged", 422)
            ws = conn.execute("select app_workspace() ws").fetchone()["ws"]
            sha, _ = self.store.put_file(ws, joined)
            storage.register(conn, self.store, ws, sha, content_type=f"media/{ext.lstrip('.')}")
            fid = self._record(conn, user, s["channel_id"], sha, s["filename"], size, ext, rights_statement, media)
            conn.execute("update upload_session set status = 'complete', finished_at = now() where id = %s", (sid,))
        except UploadError as e:
            # Returned, not raised, so the failure is recorded when the caller's transaction commits.
            conn.execute("update upload_session set status = 'failed', error = %s, finished_at = now() where id = %s",
                         (str(e), sid))
            shutil.rmtree(d, ignore_errors=True)
            return {"error": str(e), "status": e.status}
        shutil.rmtree(d, ignore_errors=True)
        return {"footage_id": str(fid), "sha256": sha, "size": size, "media": media}

    def _record(self, conn, user, channel_id, sha, filename, size, ext, rights, media) -> str:
        fid = conn.execute(
            "insert into footage (workspace_id, channel_id, sha256, filename, size_bytes, container, media, rights_note,"
            " uploaded_by, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, 'person', %s)"
            " returning id", (channel_id, sha, filename, size, ext.lstrip("."), json.dumps(media), rights.strip(),
                              user["user_id"], str(user["user_id"]))).fetchone()["id"]
        audit.append(conn, actor_kind="person", actor_ref=str(user["user_id"]), action="footage.add", subject=str(fid),
                     detail={"channel": str(channel_id), "sha256": sha, "size": size, "file": filename})
        notifications.emit(conn, kind="job.done", severity="info", title=f"Footage uploaded: {filename}",
                           body=f"{size / 1e6:.1f} MB", channel_id=channel_id, dedupe_key=f"footage:{fid}")
        return fid
