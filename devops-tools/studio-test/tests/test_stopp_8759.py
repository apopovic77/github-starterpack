"""#8759: `studio-test stopp <lauf-id>` beendet einen eigenen Lauf auf studio und keinen fremden.

Am 26.12.2026 hielten zwei hängende Läufe zwei der drei Plätze, und der Agent, der sie gestartet hatte, konnte sie nicht
beenden. Gefahren wird das echte studio-ci mit echten Prozessen, beim Client nur der ssh-Aufruf ersetzt.
"""
import fcntl
import importlib.machinery
import importlib.util
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_studio_ci_abriss_6795 import STUDIO_CI, Umgebung, _lebt, _warten  # noqa: E402

LAUF = "20261226-153800-abcdef"


def _ruf(u, *args, **env):
    return subprocess.run([sys.executable, str(STUDIO_CI), *args], env={**u.env, **env}, capture_output=True, text=True,
                          timeout=90)


def _start(u, *zusatz, eigene_sitzung=False):
    """Losgelöster Lauf. Mit eigene_sitzung startet der Test ein Kind in eigener Sitzung, wie Playwright seinen Browser."""
    merken = f"open(os.path.join({str(u.pids)!r}, str(os.getpid())), 'w').close()"
    code = f"import os, time; {merken}; time.sleep(60)"
    if eigene_sitzung:
        code = (f"import os, subprocess, sys, time; {merken}; "
                f"subprocess.Popen([sys.executable, '-c', {code!r}], start_new_session=True); time.sleep(60)")
    r = _ruf(u, "run", "ws1", ".", "none", "60", "5", "1", *zusatz, "--", sys.executable, "-c", code)
    assert r.returncode == 0, r.stderr
    assert _warten(lambda: len(u.teil_pids()) == (2 if eigene_sitzung else 1)), u.log()
    return r.stdout.strip()


def _platz_frei(u):
    with open(u.home / "ci" / "slots" / "1.lock", "r+") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
    return True


@pytest.fixture
def u(tmp_path):
    u = Umgebung(tmp_path)
    yield u
    pid = u.meta().get("pid")
    for x in u.teil_pids() + ([pid] if pid else []):
        try:
            os.kill(x, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def test_eigener_lauf_endet_ohne_reste(u):
    lauf = _start(u, "von=CloudV2-team", eigene_sitzung=True)
    assert json.loads(_ruf(u, "status", lauf).stdout)["von"] == "CloudV2-team"
    assert not _platz_frei(u) and not u.sperre_frei()
    r = _ruf(u, "stopp", lauf, "von=CloudV2-team")
    assert r.returncode == 0 and "beendet, Platz frei" in r.stdout, r.stdout + r.stderr
    # Ohne Nachwarten: Meldet stopp den Platz frei, muss er es sein.
    assert _platz_frei(u) and u.sperre_frei() and not any(_lebt(x) for x in u.teil_pids())
    assert u.meta()["status"] == "abgebrochen" and u.meta()["rc"] == 143
    assert not (u.home / "ci" / "tmp" / lauf).exists()


def test_lauf_mit_verbindung_laesst_sich_beenden(u):
    b = u.befehl(1)
    b.insert(b.index("--"), "von=Storage")
    p = subprocess.Popen(b, env=u.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         start_new_session=True)
    try:
        assert _warten(lambda: len(u.teil_pids()) == 1)
        r = _ruf(u, "stopp", u.meta()["id"], "von=Storage")
        assert r.returncode == 0 and "beendet, Platz frei" in r.stdout, r.stderr
        assert p.wait(timeout=10) == 143
    finally:
        p.stdout.close()


@pytest.mark.parametrize("zusatz, wer, text", [
    (["von=Cloud-worker"], "von=Cloud", "hat Cloud-worker gestartet, nicht Cloud"),
    ([], "von=Cloud", "nennt keinen Starter"),
])
def test_fremder_lauf_bleibt(u, zusatz, wer, text):
    lauf = _start(u, *zusatz)
    r = _ruf(u, "stopp", lauf, wer)
    assert r.returncode == 4 and text in r.stderr
    assert all(_lebt(x) for x in u.teil_pids()) and u.meta()["status"] == "läuft" and not _platz_frei(u)


def test_takt_suite_bleibt_aussen_vor(u):
    lauf = _start(u, "von=release")
    r = _ruf(u, "stopp", lauf, "von=release", STUDIO_CI_ROLLE="takt")
    assert r.returncode == 4 and "Takt-Suite" in r.stderr and all(_lebt(x) for x in u.teil_pids())


def test_zweiter_stopp_ist_kein_fehler(u):
    lauf = _start(u, "von=Storage")
    assert _ruf(u, "stopp", lauf, "von=Storage").returncode == 0
    r = _ruf(u, "stopp", lauf, "von=Storage")
    assert r.returncode == 0 and "war schon zu Ende: abgebrochen, rc 143" in r.stdout


def test_wiedervergebene_pid_bekommt_kein_signal(u):
    """Der Laufprozess ist weg, ohne ein Ergebnis zu hinterlassen, und seine PID gehört jetzt jemand anderem."""
    laeufe = u.home / "ci" / "runs"
    laeufe.mkdir(parents=True)
    fremd = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        (laeufe / f"{LAUF}.log").write_text("")
        (laeufe / f"{LAUF}.json").write_text(json.dumps({"id": LAUF, "von": "Storage", "status": "läuft", "pid": fremd.pid}))
        r = _ruf(u, "stopp", LAUF, "von=Storage")
        assert r.returncode == 0 and "läuft nicht mehr" in r.stdout, r.stderr
        assert fremd.poll() is None
    finally:
        fremd.kill()
        fremd.wait()


@pytest.mark.parametrize("args, rc", [
    ([LAUF, "von=Storage"], 3), ([LAUF], 2), (["../x", "von=Storage"], 2), ([LAUF, "von=a b"], 2), ([LAUF, "Storage"], 2),
])
def test_ungueltige_angaben(u, args, rc):
    r = _ruf(u, "stopp", *args)
    assert r.returncode == rc and "Traceback" not in r.stderr


# --------------------------------------------------------------------------- Client

@pytest.fixture
def client(monkeypatch):
    lader = importlib.machinery.SourceFileLoader("studio_test_8759", str(STUDIO_CI.parent / "studio-test"))
    m = importlib.util.module_from_spec(importlib.util.spec_from_loader("studio_test_8759", lader))
    lader.exec_module(m)
    m.rufe = []
    monkeypatch.setattr(m, "ssh", lambda args, host="studio-ci", **kw: m.rufe.append((host, args))
                        or subprocess.CompletedProcess(args, 0))
    monkeypatch.setattr(m, "kundenbenutzer", lambda: False)
    monkeypatch.setattr(m.os, "geteuid", lambda: 1000)
    for k in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "CLOUD_SESSION_NAME", "AGENT_NAME", "TMUX"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("USER", "alex")
    return m


@pytest.mark.parametrize("env, name", [
    ({"CLAUDE_CONFIG_DIR": "/home/alex/.cloud-api-bots/CloudV2-team"}, "CloudV2-team"),
    ({"CODEX_HOME": "/home/alex/.cloud-api-bots/Cloud-worker2"}, "Cloud-worker2"),
    ({"CLAUDE_CONFIG_DIR": "/home/alex/.cloud-api-bots/Project Manager/anmeldung"}, "Project-Manager"),
    ({"CLAUDE_CONFIG_DIR": "/home/alex/.claude", "AGENT_NAME": "release"}, "release"),
    ({"CLAUDE_CONFIG_DIR": "/home/alex/.cloud-api-bots"}, None),
    ({}, None),
])
def test_starter(client, monkeypatch, env, name):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert client.starter() == name


def test_client_schickt_lauf_und_agent(client, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/home/alex/.cloud-api-bots/Storage")
    for lauf, host in ((LAUF, "studio-ci"), (f"mac-{LAUF}", "mac-ci")):
        monkeypatch.setattr(sys, "argv", ["studio-test", "stopp", lauf])
        assert client.main() == 0
        assert client.rufe[-1] == (host, ["studio-ci", "stopp", LAUF, "von=Storage"])


def test_client_ohne_agent_oder_lauf(client, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["studio-test", "stopp", LAUF])
    assert client.main() == 4
    monkeypatch.setattr(sys, "argv", ["studio-test", "stopp", "x; ls"])
    with pytest.raises(SystemExit):
        client.main()
    assert client.rufe == []
