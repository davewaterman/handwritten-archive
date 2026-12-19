"""The placeholder site: invite links gate the page, and the embedding check reports memory."""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from web.app import create_app
from web.invites import make_token, read_token

SECRET = "test-secret"


class FakeEmbedder:
    def embed(self, texts):
        return [[0.0] * 384 for _ in texts]


@pytest.fixture
def client():
    return TestClient(create_app(secret=SECRET, embedder=FakeEmbedder()), base_url="https://testserver")


def test_token_round_trips_the_relative_name():
    assert read_token(make_token("Aunt Jo", SECRET), SECRET) == "Aunt Jo"


def test_tampered_token_is_refused():
    token = make_token("Jo", SECRET)
    forged = make_token("Al", SECRET).split(".")[0] + "." + token.split(".")[1]
    assert read_token(forged, SECRET) is None
    assert read_token(token, "another-secret") is None
    assert read_token("garbage", SECRET) is None


def test_token_expires_after_a_year():
    token = make_token("Jo", SECRET, issued_at=1_000)
    assert read_token(token, SECRET, now=1_000 + 364 * 86400) == "Jo"
    assert read_token(token, SECRET, now=1_000 + 366 * 86400) is None


def test_page_is_gated_without_an_invite(client):
    r = client.get("/")
    assert r.status_code == 401
    assert "invite link" in r.text


def test_invite_link_signs_in_and_page_greets_the_relative(client):
    r = client.get(f"/i/{make_token('Jo', SECRET)}", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie

    r = client.get("/")
    assert r.status_code == 200
    assert "Jo" in r.text


def test_bad_invite_link_is_refused(client):
    r = client.get("/i/not-a-real-token", follow_redirects=False)
    assert r.status_code == 401
    assert "set-cookie" not in r.headers


def test_health_needs_no_invite(client):
    assert client.get("/health").json() == {"ok": True}


def test_embed_check_is_gated_and_reports_dimensions_and_memory(client):
    assert client.get("/embed-check").status_code == 401
    client.get(f"/i/{make_token('Jo', SECRET)}")
    body = client.get("/embed-check").json()
    assert body["dimensions"] == 384
    assert body["rss_mb"] > 0


# Revoking one relative

def _signed_in(app, name, issued_at=None):
    c = TestClient(app, base_url="https://testserver")
    c.get(f"/i/{make_token(name, SECRET, issued_at=issued_at)}")
    return c


def test_old_whole_second_tokens_still_read():
    assert read_token(make_token("Jo", SECRET, issued_at=1_000), SECRET, now=2_000) == "Jo"


def test_revoked_name_is_refused_only_for_links_made_before_revoking():
    revoked = {"Jo": 5_000.0}
    old = make_token("Jo", SECRET, issued_at=4_000)
    new = make_token("Jo", SECRET, issued_at=5_000.001)
    assert read_token(old, SECRET, now=6_000, revoked=revoked) is None
    assert read_token(new, SECRET, now=6_000, revoked=revoked) == "Jo"
    assert read_token(make_token("Al", SECRET, issued_at=4_000), SECRET, now=6_000,
                      revoked=revoked) == "Al"


def test_revoking_signs_one_relative_out_on_their_next_page(tmp_path):
    app = create_app(secret=SECRET, embedder=FakeEmbedder(), data=tmp_path)
    jo, al = _signed_in(app, "Jo"), _signed_in(app, "Al")
    assert jo.get("/").status_code == 200

    (tmp_path / "revoked.json").write_text(json.dumps({"Jo": time.time() + 1}))

    assert jo.get("/").status_code == 401
    assert jo.get("/search?q=x").status_code == 401
    assert al.get("/").status_code == 200
    # Their old link no longer signs them back in.
    assert jo.get(f"/i/{jo.cookies['invite']}", follow_redirects=False).status_code == 401


def test_a_new_link_after_revoking_works(tmp_path):
    (tmp_path / "revoked.json").write_text(json.dumps({"Jo": 5_000.0}))
    app = create_app(secret=SECRET, embedder=FakeEmbedder(), data=tmp_path)
    assert _signed_in(app, "Jo").get("/").status_code == 200


def test_a_broken_revocation_file_fails_loudly_rather_than_letting_everyone_in(tmp_path):
    app = create_app(secret=SECRET, embedder=FakeEmbedder(), data=tmp_path)
    jo = _signed_in(app, "Jo")
    (tmp_path / "revoked.json").write_text("{not json")
    with pytest.raises(ValueError):
        jo.get("/")


def test_revoke_command_adds_to_the_live_list_without_dropping_others(tmp_path, monkeypatch, capsys):
    import shutil

    import pipeline.publish as publish
    from web import invites

    live = tmp_path / "volume"
    live.mkdir()
    (live / "revoked.json").write_text(json.dumps({"Al": 1_000.0}))

    def volume(cmd, *args):
        if cmd == "list":
            return {"files": [{"name": p.name} for p in live.iterdir()]}
        if cmd == "download":
            shutil.copy(live / args[0].lstrip("/"), args[1])
        if cmd == "upload":
            shutil.copy(args[0], live / args[1].lstrip("/"))
        return {}

    monkeypatch.setattr(publish, "volume", volume)
    assert invites.main(["--revoke", "Jo"]) == 0
    saved = json.loads((live / "revoked.json").read_text())
    assert saved["Al"] == 1_000.0 and saved["Jo"] > 1_000.0

    assert invites.main(["--revoked"]) == 0
    out = capsys.readouterr().out
    assert "Al: revoked" in out and "Jo: revoked" in out


def test_invite_command_prints_one_link_per_relative(monkeypatch, capsys):
    monkeypatch.setenv("SITE_URL", "https://archive.example")
    from web import invites

    monkeypatch.setenv("INVITE_SECRET", SECRET)
    assert invites.main(["Jo", "Aunt Al"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert [l.split(": ")[0] for l in lines] == ["Jo", "Aunt Al"]
    assert read_token(lines[1].rsplit("/i/", 1)[1], SECRET) == "Aunt Al"


def test_stylesheets_need_no_invite_and_every_page_links_them(client):
    for path in ("/static/site.css", "/static/tokens.css", "/static/basecoat/basecoat.cdn.min.css"):
        r = client.get(path)
        assert r.status_code == 200 and "text/css" in r.headers["content-type"]
        assert r.headers["cache-control"] == "no-cache"  # a deploy shows on the next page load
        again = client.get(path, headers={"If-None-Match": r.headers["etag"]})
        assert again.status_code == 304
    assert '/static/site.css' in client.get("/").text  # even the refusal page
