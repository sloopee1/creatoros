"""A signed-out person opening a page in the browser is sent to sign in; API callers still get a plain 401."""
from fastapi.testclient import TestClient

from creatoros import api


def test_signed_out_browser_page_redirects_but_api_stays_401():
    c = TestClient(api.create_app("postgresql://unused@127.0.0.1:1/none"))
    html = {"accept": "text/html,application/xhtml+xml"}
    r = c.get("/", headers=html, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/auth/login"
    assert c.get("/measure", headers=html, follow_redirects=False).status_code == 303
    assert c.get("/").status_code == 401                                   # no browser Accept header: plain refusal
    assert c.get("/api/v1/search?q=x", headers=html).status_code == 401    # API routes never redirect
