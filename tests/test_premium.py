import threading
import time
from urllib.request import urlopen

import pytest

from tachi import trackers
from tachi.trackers import Tracker, TrackerError


class FakeTracker(Tracker):
    key, name = "fake", "Fake"

    def __init__(self, remote):
        self.remote = remote
        self.calls = []

    def progress(self, media_id):
        return self.remote

    def set_progress(self, media_id, chapter):
        self.calls.append(chapter)
        self.remote = chapter


def test_sync_only_moves_forward():
    t = FakeTracker(remote=10)
    assert t.sync(1, 9.0) is None      # re-reading an old chapter
    assert t.sync(1, 10.5) is None     # 10.5 floors to 10: nothing new
    assert t.sync(1, 12.0) == 12
    assert t.sync(1, None) is None     # unnumbered chapter
    assert t.calls == [12]


def _hit_callback(query, delay=0.3):
    def go():
        time.sleep(delay)
        urlopen(f"http://127.0.0.1:{trackers.MAL_REDIRECT_PORT}/callback?{query}").read()
    threading.Thread(target=go, daemon=True).start()


def test_mal_redirect_catches_code():
    _hit_callback("code=abc123&state=s1")
    assert trackers._catch_redirect("http://example.invalid", "s1", False, None, timeout=5) == "abc123"


def test_mal_redirect_rejects_wrong_state():
    _hit_callback("code=abc123&state=evil")
    with pytest.raises(TrackerError):
        trackers._catch_redirect("http://example.invalid", "s1", False, None, timeout=5)
