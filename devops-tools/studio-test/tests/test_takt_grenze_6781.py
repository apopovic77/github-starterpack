"""#6781: The release account alone may run a suite for 45 minutes on studio."""
import importlib.machinery
import importlib.util
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from test_studio_ci_vorrang_6518 import ci  # noqa: F401


@pytest.mark.parametrize("role,requested,expected", [
    ("takt", 2700, 2700), ("takt", 9000, 2700), ("takt", 600, 600),
    ("entwicklung", 2700, 1800), ("", 2700, 1800), ("Takt", 2700, 1800),
])
def test_server(ci, monkeypatch, role, requested, expected):
    calls = []
    monkeypatch.setenv("STUDIO_CI_ROLLE", role)
    monkeypatch.setattr(ci, "execute", lambda *args: calls.append(args[6:8]) or 0)
    (ci.WS / "takt").mkdir()
    assert ci.cmd_run(["takt", ".", "none", str(requested), "3600", "0", "teile=6", "--", "python"], True) == 0
    assert calls == [(expected, 1800)]


@pytest.fixture
def client(tmp_path, monkeypatch):
    path = Path(__file__).resolve().parents[1] / "studio-test"
    loader = importlib.machinery.SourceFileLoader("client_6781", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)
    monkeypatch.setattr(m.os, "geteuid", lambda: 501)
    monkeypatch.setattr(m, "pausiert", lambda: None)
    monkeypatch.setattr(m, "gesperrt", lambda: None)
    monkeypatch.setattr(m, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(m, "load_conf", lambda *a: {
        "sub": ".", "setup": "none", "cmd": ["python"], "teile": 6, "wait": 60,
    })
    monkeypatch.setattr(m, "agent_name", lambda: "test")
    monkeypatch.setattr(m, "abgleich_dir", lambda *a: None)
    monkeypatch.setattr(m, "sync", lambda *a: (0, 0))
    monkeypatch.setattr(m, "LOGDIR", tmp_path)
    return m


@pytest.mark.parametrize("args,expected", [
    ([], 1800), (["--timeout", "2700"], 2700), (["--timeout", "9000"], 2700), (["--timeout", "600"], 600),
])
def test_client_remote(client, monkeypatch, args, expected):
    sent = []

    def transport(argv, **kwargs):
        sent.append(shlex.split(argv[0]))
        return subprocess.CompletedProcess(argv, 0, stdout="test")

    monkeypatch.setattr(client, "ssh", transport)
    monkeypatch.setattr(sys, "argv", ["studio-test", "--detach", *args])
    assert client.main() == 0
    assert sent[0][5:9] == [str(expected), "60", "1", "teile=6"]


@pytest.mark.parametrize("local", [True, False])
def test_local_and_fallback(client, monkeypatch, local):
    calls = []
    monkeypatch.setattr(client, "run_local", lambda *args: calls.append(args[3]) or 0)
    monkeypatch.setattr(client, "sync", lambda *a: (255, 0))
    monkeypatch.setattr(sys, "argv", ["studio-test", "--timeout", "2700"] + (["--local"] if local else []))
    assert client.main() == 0
    assert calls == [1800]
