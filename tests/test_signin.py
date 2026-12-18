"""Sign-in, sessions and access control, against a stand-in OpenID Connect provider.

The stand-in plays the passkey provider (Pocket ID in production): it signs real RS256 ID
tokens and checks PKCE. The passkey ceremony itself happens at the provider and is not
exercised here.
"""
import base64
import hashlib
import json
import time
import urllib.parse
import uuid

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from creatoros import api, audit, auth, db, identity

ISSUER = "https://id.example.test"
CLIENT = "creatoros"
SECRET = b"s" * 48


class FakeIdP:
    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = "k1"
        self.codes = {}
        self.sub = uuid.uuid4().hex  # unique per test: identities link for good
        self.email = "owner-a@example.test"
        self.email_verified = True
        self.overrides = {}
        self.alg = "RS256"

    def jwks(self):
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        jwk.update(kid=self.kid, use="sig", alg="RS256")
        return {"keys": [jwk]}

    def handler(self, req: httpx.Request):
        if req.url.path == "/.well-known/openid-configuration":
            return httpx.Response(200, json={"issuer": ISSUER, "authorization_endpoint": ISSUER + "/authorize",
                                             "token_endpoint": ISSUER + "/token", "jwks_uri": ISSUER + "/jwks"})
        if req.url.path == "/jwks":
            return httpx.Response(200, json=self.jwks())
        if req.url.path == "/token":
            form = dict(urllib.parse.parse_qsl(req.content.decode()))
            entry = self.codes.pop(form.get("code"), None)  # codes work once
            if entry is None:
                return httpx.Response(400, json={"error": "invalid_grant"})
            challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
            if challenge != entry["challenge"]:
                return httpx.Response(400, json={"error": "invalid_grant", "why": "pkce"})
            now = int(time.time())
            claims = {"iss": ISSUER, "aud": CLIENT, "sub": self.sub, "email": self.email,
                      "email_verified": self.email_verified, "nonce": entry["nonce"], "iat": now, "exp": now + 300}
            claims.update(self.overrides)
            claims = {k: v for k, v in claims.items() if v is not None}
            token = jwt.encode(claims, self.key, algorithm=self.alg, headers={"kid": self.kid}) if self.alg != "none" \
                else jwt.encode(claims, None, algorithm="none")
            return httpx.Response(200, json={"id_token": token, "token_type": "Bearer"})
        return httpx.Response(404)

    def approve(self, authorize_url: str) -> tuple[str, str]:
        """The person completes the passkey prompt; the provider redirects back with a code."""
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(authorize_url).query))
        assert q["code_challenge_method"] == "S256" and q["client_id"] == CLIENT
        code = uuid.uuid4().hex
        self.codes[code] = {"nonce": q["nonce"], "challenge": q["code_challenge"]}
        return code, q["state"]


@pytest.fixture()
def idp():
    return FakeIdP()


@pytest.fixture()
def client(dsn, idp):
    prov = auth.Provider(ISSUER, CLIENT, "client-secret", "http://testserver/auth/callback",
                         http=httpx.Client(transport=httpx.MockTransport(idp.handler)))
    app = api.create_app(dsn, provider=prov, session_secret=SECRET, cookie_secure=False)
    with TestClient(app, follow_redirects=False) as c:
        yield c


def sign_in(client, idp, workspace=None):
    r = client.get("/auth/login", params={"workspace": workspace} if workspace else None)
    assert r.status_code == 303
    code, state = idp.approve(r.headers["location"])
    return client.get("/auth/callback", params={"code": code, "state": state})


def _audit_actions(conn, ws):
    with db.tenant(conn, ws):
        return [r["action"] for r in conn.execute("select action from audit_log order by seq").fetchall()]


def test_sign_in_links_once_then_matches_on_identity(client, idp, conn, two_workspaces):
    a = two_workspaces[0]
    idp.email = a["email"]
    r = sign_in(client, idp)
    assert r.status_code == 303 and "cos_session" in r.cookies
    me = client.get("/api/v1/me").json()
    assert me["user_id"] == str(a["owner"]) and me["role"] == "owner" and me["workspace_id"] == str(a["ws"])
    with db.tenant(conn, a["ws"]):
        assert conn.execute("select count(*) n from user_identity").fetchone()["n"] == 1
    assert {"identity.link", "session.start"} <= set(_audit_actions(conn, a["ws"]))
    # Later the email at the provider changes: the linked identity still signs in, by subject.
    idp.email = "renamed@example.test"
    client.cookies.clear()
    assert sign_in(client, idp).status_code == 303
    # A different identity presenting the same email cannot take over the linked account.
    idp.sub, idp.email = "attacker", a["email"]
    client.cookies.clear()
    assert sign_in(client, idp).status_code == 401
    assert client.get("/api/v1/me").status_code == 401


@pytest.mark.parametrize("change", ["unverified_email", "unknown_email", "wrong_audience", "wrong_issuer",
                                    "expired", "alg_none", "foreign_key", "provider_error", "bad_state",
                                    "replayed_code", "wrong_nonce"])
def test_failed_sign_ins_are_refused(client, idp, two_workspaces, change):
    idp.sub, idp.email = uuid.uuid4().hex, two_workspaces[0]["email"]
    if change == "unverified_email":
        idp.email_verified = False
    elif change == "unknown_email":
        idp.email = "stranger@example.test"
    elif change == "wrong_audience":
        idp.overrides["aud"] = "some-other-app"
    elif change == "wrong_issuer":
        idp.overrides["iss"] = "https://evil.example.test"
    elif change == "expired":
        idp.overrides.update(exp=int(time.time()) - 3600, iat=int(time.time()) - 7200)
    elif change == "alg_none":
        idp.alg = "none"
    elif change == "foreign_key":
        idp.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)  # signs with a key not published
        idp.jwks = lambda k=FakeIdP().jwks(): k
    elif change == "wrong_nonce":
        idp.overrides["nonce"] = "not-this-sign-in"
    r = client.get("/auth/login")
    code, state = idp.approve(r.headers["location"])
    if change == "provider_error":
        r = client.get("/auth/callback", params={"error": "access_denied", "state": state})
    elif change == "bad_state":
        r = client.get("/auth/callback", params={"code": code, "state": "forged"})
    elif change == "replayed_code":
        kept = client.cookies.get("cos_login")  # an attacker who copied both the state cookie and the code
        assert client.get("/auth/callback", params={"code": code, "state": state}).status_code == 303
        client.cookies.clear()
        client.cookies.set("cos_login", kept, path="/auth")
        r = client.get("/auth/callback", params={"code": code, "state": state})
        assert "refused the code" in r.json()["detail"]
    else:
        r = client.get("/auth/callback", params={"code": code, "state": state})
    assert r.status_code == 401
    if change != "replayed_code":
        assert "cos_session" not in r.cookies


def test_a_tampered_state_cookie_is_refused(client, idp, two_workspaces):
    idp.sub, idp.email = uuid.uuid4().hex, two_workspaces[0]["email"]
    r = client.get("/auth/login")
    code, state = idp.approve(r.headers["location"])
    packed = client.cookies.get("cos_login")
    client.cookies.set("cos_login", packed[:-4] + "0000", path="/auth")
    assert client.get("/auth/callback", params={"code": code, "state": state}).status_code == 401


def test_sessions_expire_end_and_follow_membership(client, idp, conn, two_workspaces):
    a = two_workspaces[0]
    idp.sub, idp.email = uuid.uuid4().hex, a["email"]
    assert sign_in(client, idp).status_code == 303
    assert client.get("/api/v1/me").status_code == 200
    # Idle too long.
    with db.tenant(conn, a["ws"]):
        conn.execute("update user_session set last_seen_at = now() - interval '31 minutes'")
    assert client.get("/api/v1/me").status_code == 401
    # Past the absolute lifetime.
    client.cookies.clear()
    sign_in(client, idp)
    with db.tenant(conn, a["ws"]):
        conn.execute("update user_session set expires_at = now() - interval '1 second' where revoked_at is null")
    assert client.get("/api/v1/me").status_code == 401
    with db.tenant(conn, a["ws"]):
        reasons = {r["revoke_reason"] for r in conn.execute("select revoke_reason from user_session")}
    assert reasons == {"idle", "expired"}
    # Sign-out needs the same-site header, then ends the session for good.
    client.cookies.clear()
    sign_in(client, idp)
    old = client.cookies.get("cos_session")
    assert client.post("/auth/logout").status_code == 403
    assert client.post("/auth/logout", headers={"X-Requested-With": "CreatorOS"}).status_code == 200
    client.cookies.set("cos_session", old)
    assert client.get("/api/v1/me").status_code == 401
    # Revoking the membership ends a live session at its next request.
    client.cookies.clear()
    sign_in(client, idp)
    with db.tenant(conn, a["ws"]):
        conn.execute("update membership set revoked_at = now() where user_id = %s", (a["owner"],))
    assert client.get("/api/v1/me").status_code == 401
    assert "session.end" in _audit_actions(conn, a["ws"])


def test_session_cookies_are_locked_down(dsn, idp):
    prov = auth.Provider(ISSUER, CLIENT, "x", "https://testserver/auth/callback",
                         http=httpx.Client(transport=httpx.MockTransport(idp.handler)))
    with TestClient(api.create_app(dsn, provider=prov, session_secret=SECRET), follow_redirects=False) as c:
        cookie = c.get("/auth/login").headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    with TestClient(api.create_app(dsn), follow_redirects=False) as c:  # no provider configured
        assert c.get("/auth/login").status_code == 503
    with TestClient(api.create_app(dsn, provider=prov, session_secret=b"short"), follow_redirects=False) as c:
        assert c.get("/auth/login").status_code == 503


def test_cross_workspace_and_cross_channel_access_is_refused(client, idp, conn, two_workspaces):
    a, b = two_workspaces
    vmail = f"viewer-{uuid.uuid4().hex[:8]}@example.test"
    # A viewer in workspace A with access to one channel only.
    with db.tenant(conn, a["ws"]):
        viewer = conn.execute("insert into user_account (workspace_id, email, display_name, author_kind, author_ref)"
                              " values (app_workspace(), %s, 'V', 'step', 't') returning id", (vmail,)
                              ).fetchone()["id"]
        conn.execute("insert into membership (workspace_id, user_id, role, author_kind, author_ref)"
                     " values (app_workspace(), %s, 'viewer', 'step', 't')", (viewer,))
        auth.grant_channel(conn, by_user=a["owner"], user_id=viewer, channel_id=a["channels"][0])
        with pytest.raises(identity.NotAllowed):
            auth.grant_channel(conn, by_user=viewer, user_id=viewer, channel_id=a["channels"][1])
    idp.sub, idp.email = uuid.uuid4().hex, vmail
    assert sign_in(client, idp).status_code == 303
    seen = {c["id"] for c in client.get("/api/v1/channels").json()["channels"]}
    assert seen == {str(a["channels"][0])}
    assert client.get(f"/api/v1/channels/{a['channels'][0]}").status_code == 200
    assert client.get(f"/api/v1/channels/{a['channels'][1]}").status_code == 404  # same workspace, not granted
    assert client.get(f"/api/v1/channels/{b['channels'][0]}").status_code == 404  # other workspace
    assert client.get("/api/v1/channels/not-a-uuid").status_code == 404
    # Revoking the grant takes effect at once.
    with db.tenant(conn, a["ws"]):
        auth.revoke_channel(conn, by_user=a["owner"], user_id=viewer, channel_id=a["channels"][0])
    assert client.get(f"/api/v1/channels/{a['channels'][0]}").status_code == 404
    # A valid session secret presented under another workspace's name is worthless.
    secret = client.cookies.get("cos_session").split(".", 1)[1]
    client.cookies.set("cos_session", f"{b['ws']}.{secret}")
    assert client.get("/api/v1/me").status_code == 401
    # Asking for a workspace the identity does not belong to fails.
    client.cookies.clear()
    assert sign_in(client, idp, workspace=str(b["ws"])).status_code == 401


def test_tool_tokens_need_their_scope_and_a_live_membership(conn, two_workspaces):
    a, b = two_workspaces
    with db.tenant(conn, a["ws"]):
        tok = auth.create_api_token(conn, user_id=a["owner"], name="pc upload", scopes=["upload"])
        ws, secret = auth.split_token(tok)
        assert ws == a["ws"]
        assert auth.token_user(conn, secret, "upload")["user_id"] == a["owner"]
        assert auth.token_user(conn, secret, "admin") is None
        assert conn.execute("select count(*) n from api_token where token_hash = %s", (secret,)).fetchone()["n"] == 0
    with db.tenant(conn, b["ws"]):
        assert auth.token_user(conn, secret, "upload") is None
    with db.tenant(conn, a["ws"]):
        conn.execute("update api_token set expires_at = now() - interval '1 second'")
        assert auth.token_user(conn, secret, "upload") is None
        assert audit.verify(conn)[0]


def test_a_revoked_member_cannot_sign_in(client, idp, conn, two_workspaces):
    a = two_workspaces[0]
    idp.email = a["email"]
    assert sign_in(client, idp).status_code == 303  # links the identity
    with db.tenant(conn, a["ws"]):
        conn.execute("update membership set revoked_at = now() where user_id = %s", (a["owner"],))
    client.cookies.clear()
    assert sign_in(client, idp).status_code == 401


def test_the_server_can_reach_the_provider_by_an_internal_address(dsn, idp, conn, two_workspaces):
    """In Docker the browser uses http://localhost:1411 but the server must use http://id:1411."""
    a = two_workspaces[0]
    seen = []

    def internal_only(req):
        seen.append(req.url.host)
        if req.url.host != "id.internal":
            return httpx.Response(502)
        return idp.handler(req)
    prov = auth.Provider(ISSUER, CLIENT, "client-secret", "http://testserver/auth/callback",
                         http=httpx.Client(transport=httpx.MockTransport(internal_only)),
                         internal_url="https://id.internal", trust_email=True)
    idp.email, idp.email_verified = a["email"], False      # a self-hosted provider that does not mark emails verified
    app = api.create_app(dsn, provider=prov, session_secret=SECRET, cookie_secure=False)
    with TestClient(app, follow_redirects=False) as c:
        r = c.get("/auth/login")
        assert r.headers["location"].startswith(ISSUER + "/authorize")   # the browser still goes to the public address
        code, state = idp.approve(r.headers["location"])
        assert c.get("/auth/callback", params={"code": code, "state": state}).status_code == 303
        assert c.get("/api/v1/me").json()["user_id"] == str(a["owner"])
    assert set(seen) == {"id.internal"}


def test_unverified_emails_are_not_trusted_unless_the_provider_is_ours(client, idp, two_workspaces):
    idp.email, idp.email_verified = two_workspaces[0]["email"], False
    assert sign_in(client, idp).status_code == 401
