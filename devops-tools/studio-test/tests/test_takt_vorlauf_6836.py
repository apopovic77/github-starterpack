"""#6836: Nur den Takt vormerken und laufende Entwicklungstests geordnet beenden."""
import fcntl
import json
import os
import signal
import subprocess
import time

import pytest

from test_studio_ci_abriss_6795 import Umgebung, _lebt, _warten
from test_studio_ci_vorrang_6518 import ci, _halten  # noqa: F401


@pytest.fixture
def tor(ci, monkeypatch):
    ordner = ci.VORRANG_DATEI.parent / "vorlauf"
    ordner.mkdir(parents=True)
    monkeypatch.setattr(ci, "ungesund", lambda: None)
    monkeypatch.setattr(ci, "gate_rsync", lambda _: pytest.fail("rsync im Vorlauf"))
    monkeypatch.setattr(ci, "cmd_run", lambda *a, **k: pytest.fail("run im Vorlauf"))

    def aufruf(rolle, text):
        monkeypatch.setenv("STUDIO_CI_ROLLE", rolle)
        monkeypatch.setenv("SSH_ORIGINAL_COMMAND", text)
        with pytest.raises(SystemExit) as exc:
            ci.main(["gate"])
        return exc.value.code
    return aufruf


@pytest.mark.parametrize("text", [
    "studio-ci run", "studio-ci kurz", "studio-ci _normal", "studio-ci status 1", "studio-ci log 1",
    "studio-ci angebot run", "studio-ci aufraeumen", "studio-ci freigeben 1 1", "rsync --server .",
    "studio-ci ping 1", "studio-ci vormerken", "studio-ci vormerken 1", "studio-ci vormerken 0 1",
    "studio-ci vormerken 1 01", "studio-ci vormerken 1 2 3", "studio-ci vormerken ../1 1",
    "studio-ci vormerken 1111111111111111111111111 1", "studio-ci vormerken 1 ٣", "studio-ci gate",
])
def test_nur_vormerken_und_ping(tor, text, capsys):
    assert tor("vorlauf", text) == 2
    assert capsys.readouterr().err == "studio-ci: Vorlauf nicht erlaubt\n"


def test_vorlauf_ping(tor, capsys):
    assert tor("vorlauf", "studio-ci ping") == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_vormerkung_erneuern_und_nur_den_eigenen_versuch_freigeben(ci, tor, monkeypatch):
    pfad = ci.VORRANG_DATEI.parent / "vorlauf"
    assert tor("vorlauf", "studio-ci vormerken 12 1") == 0
    assert tor("vorlauf", "studio-ci vormerken 12 2") == 0
    assert (pfad / "12-1").read_bytes() == b""
    assert tor("entwicklung", "studio-ci freigeben 12 1") != 0
    assert tor("mac", "studio-ci vormerken 13 1") != 0
    assert len(list(pfad.iterdir())) == 2
    for _ in range(2):
        assert tor("takt", "studio-ci freigeben 12 1") == 0
    assert ci.takt_laeuft()
    assert [f.name for f in pfad.iterdir()] == ["12-2"]
    alt = time.time() - 34 * 60
    os.utime(pfad / "12-2", (alt, alt))
    assert ci.takt_laeuft()
    assert tor("takt", "studio-ci vormerken 12 2") == 0
    assert (pfad / "12-2").stat().st_mtime > alt
    jetzt = time.time()
    monkeypatch.setattr(ci.time, "time", lambda: jetzt + 35 * 60 + 1)
    assert not ci.takt_laeuft()
    assert tor("vorlauf", "studio-ci vormerken 13 1") == 0
    assert not (pfad / "12-2").exists()


def test_vorlauf_wirkt_vor_dem_fork_und_nicht_auf_kurz(ci, tor, monkeypatch, capsys):
    assert tor("vorlauf", "studio-ci vormerken 15 1") == 0
    monkeypatch.setenv("STUDIO_CI_KURZ", "1")
    assert tor("entwicklung", "studio-ci angebot run") == 0
    assert capsys.readouterr().out.strip().endswith("studio-belegt")
    assert tor("entwicklung", "studio-ci angebot kurz") == 0
    assert capsys.readouterr().out.strip() == "studio-frei"
    with _halten(ci, fcntl.LOCK_SH):
        assert tor("takt", "studio-ci freigeben 15 1") == 0
        assert ci.takt_laeuft()
    assert not ci.takt_laeuft()


def test_fehlender_ordner_ist_keine_erfolgreiche_vormerkung(ci, tor):
    (ci.VORRANG_DATEI.parent / "vorlauf").rmdir()
    assert tor("vorlauf", "studio-ci vormerken 15 1") != 0
    assert not ci.takt_laeuft()


@pytest.mark.parametrize("teile,detach", [(1, "0"), (2, "0"), (2, "1")])
def test_lauf_weicht_dem_takt(tmp_path, teile, detach):
    u = Umgebung(tmp_path)
    p = subprocess.Popen(u.befehl(teile, detach), env=u.env, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True)
    try:
        assert _warten(lambda: len(u.teil_pids()) == teile)
        assert not u.sperre_frei()
        with (tmp_path / "takt.lock").open("a") as fh:
            fcntl.flock(fh, fcntl.LOCK_SH)
            assert _warten(lambda: u.meta().get("rc") is not None, 10)
            assert u.meta()["status"] == "abgebrochen" and u.meta()["rc"] == 76
            assert p.wait(timeout=5) == (0 if detach == "1" else 76)
            assert "vom Takt verdrängt" in u.log() and "neu starten" in u.log()
            assert u.sperre_frei()
            assert _warten(lambda: not any(_lebt(pid) for pid in u.teil_pids()))
            assert not (u.home / "ci" / "tmp" / u.meta()["id"]).exists()
    finally:
        if p.poll() is None:
            p.terminate()
            p.wait(timeout=10)
        for pid in u.teil_pids():
            if _lebt(pid):
                os.kill(pid, signal.SIGTERM)



@pytest.mark.parametrize("art", ["verweis", "hart", "inhalt"])
def test_fremde_datei_bleibt_unveraendert(ci, tor, tmp_path, art):
    fremd = tmp_path / "fremd"
    fremd.write_bytes(b"fremd")
    marke = ci.VORRANG_DATEI.parent / "vorlauf" / "10-1"
    if art == "verweis":
        marke.symlink_to(fremd)
    elif art == "hart":
        os.link(fremd, marke)
    else:
        fremd.rename(marke)
        fremd = marke
    zeit = fremd.stat().st_mtime_ns
    assert tor("vorlauf", "studio-ci vormerken 10 1") == 2
    assert fremd.read_bytes() == b"fremd" and fremd.stat().st_mtime_ns == zeit


def test_vormerkung_ist_keine_laufende_suite(ci, tor):
    assert tor("vorlauf", "studio-ci vormerken 12 3") == 0
    assert ci.takt_laeuft() and not ci.suite_laeuft()
    with _halten(ci, fcntl.LOCK_SH):
        assert ci.suite_laeuft()


def test_vorlauf_weist_auch_unlesbaren_befehl_ab(tor, capsys):
    for text in ("", "studio-ci '"):
        assert tor("vorlauf", text) == 2
        assert capsys.readouterr().err == "studio-ci: Vorlauf nicht erlaubt\n"


def test_detach_bei_vormerkung_ohne_lauf_id(tmp_path):
    u = Umgebung(tmp_path)
    (tmp_path / "vorlauf").mkdir()
    (tmp_path / "vorlauf" / "123-2").touch()
    cmd = u.befehl(1, "1")
    cmd[-1] = "print('unbeabsichtigt')"
    r = subprocess.run(cmd, env=u.env, capture_output=True, timeout=10)
    assert r.returncode == 75
    assert b"vorbereitet" in r.stderr
    assert not list((u.home / "ci" / "runs").glob("*.json"))


def test_kurzlauf_bleibt_auch_mit_vormerkung_und_suite_frei(tmp_path):
    u = Umgebung(tmp_path, kurz=True)
    (tmp_path / "vorlauf").mkdir()
    (tmp_path / "vorlauf" / "123-2").touch()
    with (tmp_path / "takt.lock").open("a") as fh:
        fcntl.flock(fh, fcntl.LOCK_SH)
        cmd = u.befehl(2)
        cmd[-1] = "import sys; print(sys.argv[1])"
        r = subprocess.run(cmd, env=u.env, capture_output=True, timeout=15)
        assert r.returncode == 0, r.stdout + r.stderr
        assert all(name in r.stdout for name in (b"tests/test_a.py", b"tests/test_b.py"))


def test_signal_beim_aufraeumen_verdraengt_den_grund_nicht(ci, monkeypatch):
    class Kind:
        def wait(self, timeout):
            raise subprocess.TimeoutExpired("labor", timeout)

        def poll(self):
            return None

    monkeypatch.setattr(ci, "suite_laeuft", lambda: True)
    with pytest.raises(ci.Verdraengt) as exc:
        ci.warten_mit_vorrang(Kind(), 60)
    assert exc.value.code == 76
    # Ein weiteres Signal darf die Bereinigung im finally nicht unterbrechen.
    ci._abbruch_signal(signal.SIGTERM, None)
