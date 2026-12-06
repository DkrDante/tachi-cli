import json
import os
import time

from tachi import maintenance, sources
from tachi.config import save_config


def _isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))


def test_due_on_first_run_then_after_the_interval(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    assert maintenance.due()
    now = time.time()
    maintenance.write_json(maintenance._state_path(), {"last": now - 6 * 86400})
    assert not maintenance.due(now)
    assert maintenance.due(now + 86400)


def test_zero_days_turns_it_off(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    save_config({"auto_check_days": 0})
    assert not maintenance.due()


def test_not_due_while_one_is_running(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    maintenance.data_dir().mkdir(parents=True)
    maintenance._lock_path().write_text(f"{os.getpid()} {time.time()}")  # this process: alive
    assert maintenance.running() and not maintenance.due()
    maintenance._lock_path().write_text(f"{os.getpid()} {time.time() - 4 * 3600}")  # stale lock
    assert not maintenance.running()


def test_summary_is_shown_once(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    maintenance.write_json(maintenance._state_path(),
                           {"last": time.time(), "ok": 80, "total": 110, "sources": "updated", "shown": False})
    line = maintenance.take_unseen_summary()
    assert "80 of 110 sources work" in line and "refreshed" in line
    assert maintenance.take_unseen_summary() == ""


def test_new_source_list_is_picked_up_without_a_restart(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    reg = maintenance.data_dir() / "sources.json"
    reg.parent.mkdir(parents=True)
    site = {"id": "newsite", "name": "New Site", "lang": "en", "baseUrl": "https://new.example", "theme": "madara"}
    reg.write_text("[]")
    assert "newsite" not in sources.all_sources()
    reg.write_text(json.dumps([site]))
    os.utime(reg, (time.time() + 5, time.time() + 5))  # make sure the change is visible on coarse clocks
    assert "newsite" in sources.all_sources()
