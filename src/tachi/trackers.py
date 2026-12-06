"""Progress tracking on AniList and MyAnimeList (a Tachimanga Premium feature).

Both need an API client you register yourself (free, takes a minute):
  AniList: https://anilist.co/settings/developer
           redirect URL: https://anilist.co/api/v2/oauth/pin
  MAL:     https://myanimelist.net/apiconfig   (App Type: other)
           redirect URL: http://127.0.0.1:8642/callback
Tokens are stored owner-only in ~/.config/tachi/trackers.json.
"""

from __future__ import annotations

import json
import math
import secrets
import threading
import time
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

from . import http
from .config import config_dir, read_json, write_json

MAL_REDIRECT_PORT = 8642
MAL_REDIRECT = f"http://127.0.0.1:{MAL_REDIRECT_PORT}/callback"


class TrackerError(Exception):
    pass


def _store_path():
    return config_dir() / "trackers.json"


def load_tokens() -> dict:
    return read_json(_store_path(), {})


def save_tokens(data: dict) -> None:
    write_json(_store_path(), data, private=True)


@dataclass
class Match:
    id: int
    title: str
    chapters: int | None
    status: str | None


class Tracker:
    key = ""
    name = ""

    @property
    def creds(self) -> dict:
        return load_tokens().get(self.key, {})

    @property
    def logged_in(self) -> bool:
        return bool(self.creds.get("access_token"))

    def logout(self) -> None:
        data = load_tokens()
        data.pop(self.key, None)
        save_tokens(data)

    def search(self, query: str) -> list[Match]: ...
    def progress(self, media_id: int) -> int: ...
    def set_progress(self, media_id: int, chapter: int) -> None: ...

    def sync(self, media_id: int, chapter_number: float | None) -> int | None:
        """Raise remote progress to this chapter (never lowers it). Returns the new value if changed."""
        if chapter_number is None:
            return None
        chapter = int(math.floor(chapter_number))
        if chapter <= 0 or chapter <= self.progress(media_id):
            return None
        self.set_progress(media_id, chapter)
        return chapter


# --------------------------------------------------------------------- AniList
class AniList(Tracker):
    key, name = "anilist", "AniList"
    API = "https://graphql.anilist.co"

    def login_url(self, client_id: str) -> str:
        return f"https://anilist.co/api/v2/oauth/authorize?client_id={client_id}&response_type=token"

    def save_login(self, client_id: str, token: str) -> str:
        data = load_tokens()
        data[self.key] = {"client_id": client_id, "access_token": token.strip()}
        save_tokens(data)
        viewer = self._gql("query { Viewer { id name } }")["Viewer"]
        data[self.key]["user"] = viewer["name"]
        save_tokens(data)
        return viewer["name"]

    def _gql(self, query: str, variables: dict | None = None) -> dict:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.logged_in:
            headers["Authorization"] = f"Bearer {self.creds['access_token']}"
        r = http.request("POST", self.API, headers=headers, api=True, ok404=True,
                         data=json.dumps({"query": query, "variables": variables or {}}))
        body = r.json()
        if body.get("errors"):
            msg = body["errors"][0].get("message", "AniList error")
            if r.status_code in (400, 401) and "token" in msg.lower():
                raise TrackerError("AniList login expired: run `tachi track login anilist` again")
            raise TrackerError(f"AniList: {msg}")
        return body["data"]

    def search(self, query: str) -> list[Match]:
        q = """query ($q: String) { Page(perPage: 10) { media(search: $q, type: MANGA) {
                 id chapters status title { english romaji } } } }"""
        return [Match(m["id"], m["title"]["english"] or m["title"]["romaji"], m["chapters"], m["status"])
                for m in self._gql(q, {"q": query})["Page"]["media"]]

    def progress(self, media_id: int) -> int:
        q = "query ($id: Int) { Media(id: $id) { mediaListEntry { progress } } }"
        entry = self._gql(q, {"id": media_id})["Media"]["mediaListEntry"]
        return (entry or {}).get("progress") or 0

    def set_progress(self, media_id: int, chapter: int) -> None:
        m = """mutation ($id: Int, $p: Int) { SaveMediaListEntry(mediaId: $id, progress: $p, status: CURRENT) { id } }"""
        self._gql(m, {"id": media_id, "p": chapter})


# ---------------------------------------------------------------- MyAnimeList
class MyAnimeList(Tracker):
    key, name = "mal", "MyAnimeList"
    API = "https://api.myanimelist.net/v2"

    def login(self, client_id: str, open_browser: bool = True, on_url=None) -> str:
        """PKCE (plain) authorisation-code flow; a one-shot local server catches the redirect."""
        verifier = secrets.token_urlsafe(64)[:128]
        state = secrets.token_urlsafe(16)
        url = "https://myanimelist.net/v1/oauth2/authorize?" + urlencode({
            "response_type": "code", "client_id": client_id, "code_challenge": verifier,
            "code_challenge_method": "plain", "redirect_uri": MAL_REDIRECT, "state": state})
        code = _catch_redirect(url, state, open_browser, on_url)
        tok = self._token({"client_id": client_id, "grant_type": "authorization_code", "code": code,
                           "code_verifier": verifier, "redirect_uri": MAL_REDIRECT})
        data = load_tokens()
        data[self.key] = {"client_id": client_id, **tok}
        save_tokens(data)
        me = self._api("GET", "/users/@me")
        data[self.key]["user"] = me.get("name")
        save_tokens(data)
        return me.get("name", "?")

    def _token(self, form: dict) -> dict:
        r = http.request("POST", "https://myanimelist.net/v1/oauth2/token", data=form, api=True, ok404=True)
        if r.status_code >= 400:
            raise TrackerError(f"MAL token request failed: HTTP {r.status_code} {r.text[:200]}")
        t = r.json()
        return {"access_token": t["access_token"], "refresh_token": t.get("refresh_token"),
                "expires_at": int(time.time()) + int(t.get("expires_in", 3600)) - 60}

    def _refresh(self) -> None:
        c = self.creds
        if not c.get("refresh_token"):
            raise TrackerError("MAL login expired: run `tachi track login mal` again")
        tok = self._token({"client_id": c["client_id"], "grant_type": "refresh_token", "refresh_token": c["refresh_token"]})
        data = load_tokens()
        data[self.key] = {**c, **tok}
        save_tokens(data)

    def _api(self, method: str, path: str, params=None, form=None, retried=False) -> dict:
        if not self.logged_in:
            raise TrackerError("Not logged in to MyAnimeList: run `tachi track login mal`")
        if time.time() > self.creds.get("expires_at", 1 << 62):
            self._refresh()
        headers = {"Authorization": f"Bearer {self.creds['access_token']}"}
        r = http.request(method, self.API + path, params=params, data=form, headers=headers, api=True, ok404=True)
        if r.status_code == 401 and not retried:
            self._refresh()
            return self._api(method, path, params, form, retried=True)
        if r.status_code == 404:
            return {}
        if r.status_code >= 400:
            raise TrackerError(f"MAL: HTTP {r.status_code} {r.text[:150]}")
        return r.json()

    def search(self, query: str) -> list[Match]:
        r = self._api("GET", "/manga", params={"q": query[:64], "limit": "10", "fields": "num_chapters,status"})
        return [Match(d["node"]["id"], d["node"]["title"], d["node"].get("num_chapters") or None, d["node"].get("status"))
                for d in r.get("data", [])]

    def progress(self, media_id: int) -> int:
        r = self._api("GET", f"/manga/{media_id}", params={"fields": "my_list_status"})
        return (r.get("my_list_status") or {}).get("num_chapters_read", 0)

    def set_progress(self, media_id: int, chapter: int) -> None:
        self._api("PATCH", f"/manga/{media_id}/my_list_status",
                  form={"num_chapters_read": str(chapter), "status": "reading"})


def _catch_redirect(url: str, state: str, open_browser: bool, on_url, timeout: float = 300) -> str:
    result: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            pass

        def do_GET(self):
            q = parse_qs(urlparse(self.path).query)
            ok = q.get("state", [""])[0] == state and "code" in q
            if ok:
                result["code"] = q["code"][0]
            else:
                result["error"] = q.get("error", ["state mismatch"])[0]
            msg = "tachi: logged in, you can close this tab." if ok else f"tachi: login failed ({result['error']})."
            body = f"<html><body style='font-family:sans-serif;padding:3em'>{msg}</body></html>".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer(("127.0.0.1", MAL_REDIRECT_PORT), Handler)
    server.timeout = 1
    if on_url:
        on_url(url)
    if open_browser:
        webbrowser.open(url)
    deadline = time.time() + timeout
    try:
        while not result and time.time() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    if "code" not in result:
        raise TrackerError(f"MAL login failed: {result.get('error', 'timed out')}")
    return result["code"]


TRACKERS: dict[str, Tracker] = {"anilist": AniList(), "mal": MyAnimeList()}


def sync_chapter(tracking: dict, chapter_number: float | None) -> list[str]:
    """Push progress for every tracker linked to a title. Returns human-readable notes."""
    notes = []
    for key, media_id in (tracking or {}).items():
        t = TRACKERS.get(key)
        if not t or not t.logged_in:
            continue
        try:
            new = t.sync(int(media_id), chapter_number)
            if new:
                notes.append(f"{t.name}: progress → {new}")
        except Exception as e:
            notes.append(f"{t.name}: sync failed ({e})")
    return notes


def sync_in_background(tracking: dict, chapter_number: float | None, report=print) -> None:
    if not tracking:
        return

    def run():
        for note in sync_chapter(tracking, chapter_number):
            report(note)
    threading.Thread(target=run, daemon=True).start()
