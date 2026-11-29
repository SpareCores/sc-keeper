"""Shutdown is left to uvicorn: no signal handlers of our own. The database files are
deleted in the lifespan shutdown (after requests are drained) and at interpreter exit
(when the lifespan shutdown is skipped, or there is no server at all)."""

import signal
import subprocess
import sys
from os.path import exists

import pytest
from fastapi.testclient import TestClient

from sc_keeper import database
from sc_keeper.api import app
from sc_keeper.database import Database, session


def test_app_installs_no_signal_handlers():
    """uvicorn installs its handlers, then imports the app: the app must keep them, or
    uvicorn never starts its graceful shutdown."""
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
    assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL


def test_ctrl_c_during_first_load_cleans_up(monkeypatch):
    """Ctrl+C while the first database build runs stops right away and cleans up,
    then gives SIGINT back to whoever had it (uvicorn)."""

    class InterruptedEvent:
        def wait(self):
            assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
            raise KeyboardInterrupt

    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)  # stands in for uvicorn's
    calls = []
    monkeypatch.setattr(session, "updated", InterruptedEvent())
    monkeypatch.setattr(session, "cleanup", lambda *args: calls.append(args))
    try:
        with pytest.raises(KeyboardInterrupt):
            database._wait_for_first_load()
        assert calls == [()]
        assert signal.getsignal(signal.SIGINT) == signal.SIG_IGN
    finally:
        signal.signal(signal.SIGINT, previous)


def test_cleanup_deletes_file_being_built(tmp_path):
    db = Database()  # not started
    kept, building = tmp_path / "kept", tmp_path / "building"
    kept.touch()
    building.touch()
    db.tmpfiles.append(str(kept))
    db.building = str(building)
    db.cleanup(2)  # during a refresh: the file being built stays
    assert building.exists()
    db.cleanup()
    assert not kept.exists() and not building.exists()


def test_lifespan_shutdown_cleans_up(monkeypatch):
    calls = []
    monkeypatch.setattr(session, "cleanup", lambda *args: calls.append(args))
    with TestClient(app) as client:
        assert client.get("/ping").status_code == 200
        assert calls == []  # not while serving
    assert calls == [()]


def test_exit_deletes_database_files():
    """A process loading the database leaves no SQLite copy behind when it exits."""
    code = "from sc_keeper.database import session; print('TMP', session.tmpfiles[-1])"
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    tmpfile = next(
        line.split(" ", 1)[1]
        for line in result.stdout.splitlines()
        if line.startswith("TMP ")
    )
    assert not exists(tmpfile)
