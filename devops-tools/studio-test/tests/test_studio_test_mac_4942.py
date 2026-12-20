"""#4942: Rückfall von studio-test auf mac (macOS) und Ablage von Pause/Sperre ohne /var/lib/agentos.

Unter macOS gibt es kein systemd und kein ionice. Der Rückfall nimmt agentos-schwer (ein schwerer Job zugleich,
#3924), nice und taskpolicy -b und teilt nicht auf. Unter Linux bleibt alles wie bisher.
"""
import importlib.machinery
import importlib.util
import sys
from pathlib import Path

import pytest

HIER = Path(__file__).resolve().parent.parent


def _laden(name):
    l = importlib.machinery.SourceFileLoader(name, str(HIER / "studio-test"))
    s = importlib.util.spec_from_loader(name, l)
    m = importlib.util.module_from_spec(s)
    l.exec_module(m)
    return m


st = _laden("studio_test_mac_4942")


class Lauf:
    def __init__(self, rc=0):
        self.rc = rc
        self.aufrufe = []

    def __call__(self, args, **kw):
        self.aufrufe.append((list(args), kw))
        return type("R", (), {"returncode": self.rc})()


@pytest.fixture
def welt(tmp_path, monkeypatch):
    wd = tmp_path / "repo"
    wd.mkdir()
    schwer = tmp_path / "agentos-schwer"
    schwer.write_text("#!/bin/sh\nexit 0\n")
    schwer.chmod(0o755)
    monkeypatch.setattr(st, "SCHWER", schwer)
    monkeypatch.setattr(st, "PLATZ_DIR", tmp_path / "plaetze")  # #6589: nicht die echten Plätze am Kern belegen
    monkeypatch.setattr(st, "repo_name", lambda root: "cloud-api")
    monkeypatch.setattr(st.sys, "platform", "darwin")
    # Fester Rechnername: Am Kern hiesse er „arkserver“, und genau das darf die mac-Ausgabe nicht enthalten (#5310).
    monkeypatch.setattr(st.socket, "gethostname", lambda: "AP.local")
    lauf = Lauf()
    monkeypatch.setattr(st.subprocess, "run", lauf)
    monkeypatch.setattr(st.shutil, "which", lambda name, path=None: "/opt/homebrew/bin/timeout" if name == "timeout" else None)
    conf = {"sub": "", "setup": "none", "cmd": ["python3", "-m", "pytest", "-q"], "teile": 1}
    return wd, schwer, lauf, conf


def test_mac_rueckfall_ueber_agentos_schwer_nice_taskpolicy(welt, capsys):
    wd, schwer, lauf, conf = welt
    assert st.run_local(wd, conf, ["tests/test_x.py"], 900) == 0
    assert len(lauf.aufrufe) == 1
    args, kw = lauf.aufrufe[0]
    assert args == [str(schwer), "--name", "studio-test:cloud-api", "--warten", "30", "--",
                    "nice", "-n", "15", "taskpolicy", "-b", "/opt/homebrew/bin/timeout", "-k", "60", "900",
                    "python3", "-m", "pytest", "-q", "tests/test_x.py"]
    assert kw["cwd"] == wd
    tmpdir = Path(kw["env"]["TMPDIR"])
    assert tmpdir.name.startswith("studio-test-lokal-") and not tmpdir.exists()  # eigenes TMPDIR, danach geräumt
    err = capsys.readouterr().err
    assert "läuft lokal (" in err and "agentos-schwer, nice, taskpolicy -b" in err
    assert "systemd" not in err and "arkserver" not in err


def test_mac_ohne_agentos_schwer_nur_nice_taskpolicy(welt, capsys):
    wd, schwer, lauf, conf = welt
    schwer.unlink()
    assert st.run_local(wd, conf, [], 60) == 0
    args, _ = lauf.aufrufe[0]
    assert args[:6] == ["nice", "-n", "15", "taskpolicy", "-b", "/opt/homebrew/bin/timeout"]
    assert "fehlt, nur nice und taskpolicy -b" in capsys.readouterr().err


def test_mac_teilt_nicht_auf(welt, capsys):
    wd, schwer, lauf, conf = welt
    conf["teile"] = 6
    assert st.run_local(wd, conf, [], 60) == 0
    assert len(lauf.aufrufe) == 1
    assert "ohne Aufteilen (statt 6 Teile)" in capsys.readouterr().err


def test_mac_sperre_belegt_gibt_75_mit_hinweis(welt, capsys):
    wd, schwer, lauf, conf = welt
    lauf.rc = 75
    assert st.run_local(wd, conf, [], 60) == 75
    assert "Sperre nach 30 min noch belegt, nichts gestartet" in capsys.readouterr().err


def test_mac_rueckfall_meldung_nennt_lokal(welt, capsys):
    wd, schwer, lauf, conf = welt
    assert st.fallback(wd, conf, [], 60, 255, "studio nicht erreichbar") == 0
    err = capsys.readouterr().err
    assert "studio nicht erreichbar, Rückfall lokal (" in err


def test_linux_bleibt_bei_systemd_und_ionice(welt, monkeypatch):
    wd, schwer, lauf, conf = welt
    monkeypatch.setattr(st.sys, "platform", "linux")
    lauf.rc = 1  # systemd-run --user nicht verfügbar
    st.run_local(wd, conf, [], 60)
    probe = lauf.aufrufe[0][0]
    assert probe[0] == "systemd-run"
    args = lauf.aufrufe[1][0]
    assert args[:5] == ["nice", "-n", "15", "ionice", "-c3"]
    assert str(schwer) not in args


def test_pause_und_sperre_unter_macos_im_heim_aus_pwd(tmp_path, monkeypatch):
    """M1: Das Heim kommt aus pwd, nicht aus $HOME; ein fremdes HOME aendert nichts."""
    import pwd
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: type("P", (), {"pw_dir": str(tmp_path)})())
    monkeypatch.setenv("HOME", str(tmp_path / "fremdes-home"))
    monkeypatch.delenv("STUDIO_TEST_SCHWER", raising=False)
    m = _laden("studio_test_mac_4942_darwin")
    basis = tmp_path / "Library" / "Application Support" / "arkturian" / "studio-test"
    assert m.PAUSE_DATEI == basis / "studio-test.pause"
    assert m.SPERR_DATEI == basis / "studio-gesperrt"
    assert m.SCHWER == tmp_path / ".local" / "bin" / "agentos-schwer"


def test_mac_ohne_timeout_begrenzt_selbst(welt, monkeypatch, capsys):
    """N1: Ohne timeout-Programm setzt studio-test das Zeitlimit selbst ueber die Prozessgruppe."""
    wd, schwer, lauf, conf = welt
    monkeypatch.setattr(st.shutil, "which", lambda name, path=None: None)
    gestartet = []

    class P:
        pid = 4242

        def __init__(self, args, **kw):
            gestartet.append((list(args), kw))

        def wait(self, timeout=None):
            gestartet.append(("wait", timeout))
            return 0

    monkeypatch.setattr(st.subprocess, "Popen", P)
    assert st.run_local(wd, conf, [], 60) == 0
    args, kw = gestartet[0]
    assert not any(Path(x).name in ("timeout", "gtimeout") for x in args) and kw["start_new_session"] is True
    assert "das Zeitlimit setzt studio-test selbst" in capsys.readouterr().err
    assert ("wait", 60 + 30 * 60) in gestartet  # N3: Wartezeit von agentos-schwer zaehlt nicht ins Testlimit


def test_quelltext_laeuft_unter_python_3_9():
    """R1: Auf mac laeuft ohne pyenv /usr/bin/python3 3.9. Keine Schluesselwoerter, die es erst ab 3.10 gibt."""
    text = (HIER / "studio-test").read_text()
    for neu_ab_310 in ("ignore_cleanup_errors", "strict=True", "match ", "removeprefix(", "| None", "kw_only"):
        assert neu_ab_310 not in text, neu_ab_310


def test_pause_und_sperre_unter_linux_in_eigenem_ordner(monkeypatch):
    """#7815: nicht in /var/lib, dort sperrt die Kern-Sperre jeden Ordner ohne Paket fuer Kundenbenutzer."""
    monkeypatch.setattr(sys, "platform", "linux")
    m = _laden("studio_test_mac_4942_linux")
    assert m.PAUSE_DATEI == Path("/etc/studio-test/studio-test.pause")
    assert m.SPERR_DATEI == Path("/etc/studio-test/studio-gesperrt")
