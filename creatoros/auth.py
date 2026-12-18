"""Sign-in, sessions, tool tokens and channel access (Phase 1, work package 9).

People sign in at an OpenID Connect provider that uses passkeys. Pocket ID (open source,
passkey-only) is the intended provider; any certified OIDC provider works. CreatorOS uses the
authorization-code flow with PKCE, a state value and a nonce, checks the ID token's signature,
issuer, audience, expiry and nonce, and never sees or stores a password.

After sign-in CreatorOS keeps its own session: the cookie holds "<workspace>.<secret>", the
database holds only a hash of the secret. Sessions end after an absolute lifetime, after a
period without use, on sign-out, or the moment the person's membership is revoked.

Tool tokens (for the PC upload tool) use the existing api_token table with named scopes.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid
from dataclasses import dataclass

import httpx
import jwt
import psycopg

from . import audit, db, notifications
from .identity import NotAllowed

SESSION_HOURS = 12
IDLE_SECONDS = 30 * 60
LOGIN_SECONDS = 600
ALLOWED_ALGS = ["RS256", "ES256", "EdDSA", "PS256"]


class SignInError(PermissionError):
    pass


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def split_token(token: str) -> tuple[uuid.UUID, str] | None:
    ws, dot, secret = token.partition(".")
    if not dot or len(secret) < 32:
        return None
    try:
        return uuid.UUID(ws), secret
    except ValueError:
        return None


# -- the provider -------------------------------------------------------------------

@dataclass
class Provider:
    issuer: str
    client_id: str
    client_secret: str
    redirect_uri: str
    http: httpx.Client | None = None
    internal_url: str | None = None   # how the server reaches the provider when the browser's address won't do (Docker)
    trust_email: bool = False         # a self-hosted provider whose accounts the owner creates: its emails count as verified

    def __post_init__(self):
        self.http = self.http or httpx.Client(timeout=10)
        self._meta = None
        self._keys = None

    def meta(self) -> dict:
        if self._meta is None:
            base = (self.internal_url or self.issuer).rstrip("/")
            m = self.http.get(base + "/.well-known/openid-configuration").raise_for_status().json()
            if m.get("issuer") != self.issuer:
                raise SignInError("provider metadata names a different issuer")
            if self.internal_url:   # server-to-server calls go the internal way; the browser keeps the public address
                for k in ("token_endpoint", "jwks_uri"):
                    if m.get(k, "").startswith(self.issuer.rstrip("/")):
                        m[k] = base + m[k][len(self.issuer.rstrip("/")):]
            self._meta = m
        return self._meta

    def _jwks(self, refresh=False) -> jwt.PyJWKSet:
        if self._keys is None or refresh:
            self._keys = jwt.PyJWKSet.from_dict(self.http.get(self.meta()["jwks_uri"]).raise_for_status().json())
        return self._keys

    def authorize_url(self, state: str, nonce: str, verifier: str) -> str:
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        q = httpx.QueryParams({"response_type": "code", "client_id": self.client_id, "redirect_uri": self.redirect_uri,
                               "scope": "openid email profile", "state": state, "nonce": nonce,
                               "code_challenge": challenge, "code_challenge_method": "S256"})
        return f"{self.meta()['authorization_endpoint']}?{q}"

    def exchange(self, code: str, verifier: str, nonce: str) -> dict:
        r = self.http.post(self.meta()["token_endpoint"], data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri,
            "code_verifier": verifier}, auth=(self.client_id, self.client_secret))
        if r.status_code != 200:
            raise SignInError(f"the provider refused the code ({r.status_code})")
        id_token = r.json().get("id_token")
        if not id_token:
            raise SignInError("the provider returned no ID token")
        return self.verify(id_token, nonce)

    def verify(self, id_token: str, nonce: str) -> dict:
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError as e:
            raise SignInError(f"unreadable ID token: {e}")
        if header.get("alg") not in ALLOWED_ALGS:
            raise SignInError(f"ID token algorithm {header.get('alg')!r} is not accepted")
        kid = header.get("kid")
        try:
            key = self._jwks()[kid] if kid else None
        except KeyError:
            try:
                key = self._jwks(refresh=True)[kid]
            except KeyError:
                raise SignInError("ID token signed with an unknown key")
        if key is None:
            raise SignInError("ID token names no key")
        try:
            claims = jwt.decode(id_token, key=key.key, algorithms=[header["alg"]], audience=self.client_id,
                                issuer=self.issuer, leeway=60, options={"require": ["exp", "iat", "sub", "iss", "aud"]})
        except jwt.PyJWTError as e:
            raise SignInError(f"ID token rejected: {e}")
        if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
            raise SignInError("ID token nonce does not match this sign-in")
        return claims


# -- the short-lived sign-in state (a signed cookie, no table) ----------------------

def pack_login(secret: bytes, workspace: str | None) -> tuple[str, dict]:
    st = {"state": secrets.token_urlsafe(24), "nonce": secrets.token_urlsafe(24),
          "verifier": secrets.token_urlsafe(48), "ws": workspace, "exp": int(time.time()) + LOGIN_SECONDS}
    body = base64.urlsafe_b64encode(json.dumps(st, separators=(",", ":")).encode()).decode()
    sig = hmac.new(secret, body.encode(), "sha256").hexdigest()
    return f"{body}.{sig}", st


def unpack_login(secret: bytes, cookie: str, state: str) -> dict:
    body, _, sig = (cookie or "").rpartition(".")
    if not body or not hmac.compare_digest(hmac.new(secret, body.encode(), "sha256").hexdigest(), sig):
        raise SignInError("sign-in state missing or altered")
    st = json.loads(base64.urlsafe_b64decode(body))
    if st["exp"] < time.time():
        raise SignInError("sign-in took too long; start again")
    if not hmac.compare_digest(st["state"], state or ""):
        raise SignInError("sign-in state does not match")
    return st


def choose_workspace(conn: psycopg.Connection, claims: dict, wanted: str | None) -> dict:
    email = claims.get("email") if claims.get("email_verified") is True else None
    found = db.signin_candidates(conn, claims["iss"], claims["sub"], email)
    if wanted:
        found = [c for c in found if str(c["workspace_id"]) == wanted]
    if not found:
        raise SignInError("this identity has no access to CreatorOS")
    linked = [c for c in found if c["linked"]]
    pick = linked or found
    if len({c["workspace_id"] for c in pick}) > 1:
        raise SignInError("this identity belongs to several workspaces; choose one")
    return pick[0]


# -- sessions (all inside db.tenant) -----------------------------------------------

def start_session(conn: psycopg.Connection, *, user_id, claims: dict, link: bool,
                  hours: float = SESSION_HOURS, idle_seconds: int = IDLE_SECONDS) -> str:
    if link:
        conn.execute("insert into user_identity (workspace_id, user_id, issuer, subject, author_kind, author_ref)"
                     " values (app_workspace(), %s, %s, %s, 'step', 'auth.sign_in')",
                     (user_id, claims["iss"], claims["sub"]))
        audit.append(conn, actor_kind="person", actor_ref=str(user_id), action="identity.link",
                     subject=str(user_id), detail={"issuer": claims["iss"]})
        notifications.emit(conn, kind="security", severity="action", title="A new sign-in identity was linked",
                           body=f"Issuer {claims['iss']}. If this was not you, revoke the membership now.",
                           dedupe_key=f"link:{claims['iss']}:{claims['sub']}")
    secret = secrets.token_urlsafe(32)
    conn.execute("insert into user_session (workspace_id, user_id, token_hash, expires_at, idle_seconds,"
                 " author_kind, author_ref) values (app_workspace(), %s, %s, now() + make_interval(secs => %s), %s,"
                 " 'step', 'auth.sign_in')", (user_id, _hash(secret), hours * 3600, idle_seconds))
    audit.append(conn, actor_kind="person", actor_ref=str(user_id), action="session.start",
                 subject=str(user_id), detail={"issuer": claims["iss"]})
    ws = conn.execute("select app_workspace() as ws").fetchone()["ws"]
    return f"{ws}.{secret}"


def session_user(conn: psycopg.Connection, secret: str) -> dict | None:
    """The person behind a live session, or None. Touches the idle clock."""
    row = conn.execute(
        "select s.id, s.user_id, m.role, s.expires_at, s.revoked_at,"
        "       (s.last_seen_at + make_interval(secs => s.idle_seconds)) < now() as idle,"
        "       s.expires_at < now() as expired"
        "  from user_session s left join membership m on m.user_id = s.user_id and m.revoked_at is null"
        " where s.token_hash = %s", (_hash(secret),)).fetchone()
    if row is None or row["revoked_at"] is not None:
        return None
    if row["expired"] or row["idle"] or row["role"] is None:
        reason = "expired" if row["expired"] else "idle" if row["idle"] else "membership revoked"
        conn.execute("update user_session set revoked_at = now(), revoke_reason = %s where id = %s", (reason, row["id"]))
        audit.append(conn, actor_kind="step", actor_ref="auth", action="session.end", subject=str(row["user_id"]),
                     detail={"reason": reason})
        return None
    conn.execute("update user_session set last_seen_at = now() where id = %s", (row["id"],))
    return {"session_id": row["id"], "user_id": row["user_id"], "role": row["role"]}


def end_session(conn: psycopg.Connection, secret: str, *, everywhere: bool = False) -> int:
    me = conn.execute("select id, user_id from user_session where token_hash = %s and revoked_at is null",
                      (_hash(secret),)).fetchone()
    if me is None:
        return 0
    if everywhere:
        n = conn.execute("update user_session set revoked_at = now(), revoke_reason = 'signed out everywhere'"
                         " where user_id = %s and revoked_at is null", (me["user_id"],)).rowcount
    else:
        n = conn.execute("update user_session set revoked_at = now(), revoke_reason = 'signed out' where id = %s",
                         (me["id"],)).rowcount
    audit.append(conn, actor_kind="person", actor_ref=str(me["user_id"]), action="session.end",
                 subject=str(me["user_id"]), detail={"reason": "sign-out", "sessions": n})
    return n


# -- tool tokens -------------------------------------------------------------------

def create_api_token(conn: psycopg.Connection, *, user_id, name: str, scopes: list[str], days: int = 90) -> str:
    secret = secrets.token_urlsafe(32)
    conn.execute("insert into api_token (workspace_id, user_id, name, token_hash, scopes, expires_at, author_kind,"
                 " author_ref) values (app_workspace(), %s, %s, %s, %s, now() + make_interval(days => %s), 'person', %s)",
                 (user_id, name, _hash(secret), scopes, days, str(user_id)))
    audit.append(conn, actor_kind="person", actor_ref=str(user_id), action="api_token.create", subject=name,
                 detail={"scopes": scopes, "days": days})
    notifications.emit(conn, kind="security", severity="action", title=f"Tool token '{name}' was created",
                       body=f"Scopes: {', '.join(scopes)}; expires in {days} days.")
    ws = conn.execute("select app_workspace() as ws").fetchone()["ws"]
    return f"{ws}.{secret}"


def token_user(conn: psycopg.Connection, secret: str, scope: str) -> dict | None:
    row = conn.execute(
        "select t.id, t.user_id, m.role from api_token t join membership m on m.user_id = t.user_id"
        " and m.revoked_at is null where t.token_hash = %s and t.revoked_at is null and t.expires_at > now()"
        " and %s = any(t.scopes)", (_hash(secret), scope)).fetchone()
    if row is None:
        return None
    conn.execute("update api_token set last_used_at = now() where id = %s", (row["id"],))
    return {"user_id": row["user_id"], "role": row["role"], "token_id": row["id"]}


# -- channel access ----------------------------------------------------------------

def grant_channel(conn: psycopg.Connection, *, by_user, user_id, channel_id) -> None:
    if _role(conn, by_user) != "owner":
        raise NotAllowed("only an owner grants channel access")
    conn.execute("insert into channel_access (workspace_id, user_id, channel_id, author_kind, author_ref)"
                 " values (app_workspace(), %s, %s, 'person', %s) on conflict do nothing",
                 (user_id, channel_id, str(by_user)))
    audit.append(conn, actor_kind="person", actor_ref=str(by_user), action="channel_access.grant",
                 subject=str(channel_id), detail={"user": str(user_id)})


def revoke_channel(conn: psycopg.Connection, *, by_user, user_id, channel_id) -> None:
    if _role(conn, by_user) != "owner":
        raise NotAllowed("only an owner revokes channel access")
    conn.execute("update channel_access set revoked_at = now() where user_id = %s and channel_id = %s"
                 " and revoked_at is null", (user_id, channel_id))
    audit.append(conn, actor_kind="person", actor_ref=str(by_user), action="channel_access.revoke",
                 subject=str(channel_id), detail={"user": str(user_id)})


def _role(conn, user_id) -> str | None:
    r = conn.execute("select role from membership where user_id = %s and revoked_at is null", (user_id,)).fetchone()
    return r["role"] if r else None


def channels_for(conn: psycopg.Connection, user_id) -> list[dict]:
    if _role(conn, user_id) == "owner":
        return conn.execute("select id, name, youtube_channel_id, status from channel order by name").fetchall()
    return conn.execute(
        "select c.id, c.name, c.youtube_channel_id, c.status from channel c join channel_access a"
        " on a.channel_id = c.id and a.revoked_at is null where a.user_id = %s order by c.name", (user_id,)).fetchall()


def may_reach_channel(conn: psycopg.Connection, user_id, channel_id) -> bool:
    try:
        channel_id = uuid.UUID(str(channel_id))
    except ValueError:
        return False
    return any(c["id"] == channel_id for c in channels_for(conn, user_id))
