"""#5396: Rückfall von studio-test auf arkserver (Linux) mit eigenem TMPDIR je Lauf, auch ohne Aufteilen.

Agenten-Panes haben oft kein TMPDIR. TEST_CMD mancher Repos baut darauf (cloud-api: mkdir -p "$TMPDIR/daten").
Ohne eigenes TMPDIR wird daraus "/daten", mkdir scheitert, und kein Test läuft. Der Lauf bekommt deshalb wie auf mac
und wie im aufgeteilten Zweig ein eigenes TMPDIR, das danach wieder weg ist. Der Rückgabewert bleibt der des Befehls.
"""
import importlib.machinery
import importlib.util
from pathlib import Path

import pytest

HIER = Path(__file__).resolve().parent.parent


def _laden(name):
    l = importlib.machinery.SourceFileLoader(name, str(HIER / "studio-test"))
    s = importlib.util.spec_from_loader(name, l)
    m = importlib.util.module_from_spec(s)
    l.exec_module(m)
    return m


st = _laden("studio_test_linux_tmpdir_5396")

# Derselbe Aufbau wie TEST_CMD von cloud-api, nur ohne pytest: legt "$TMPDIR/daten" an, merkt sich den Pfad und
# endet mit dem Rückgabewert aus RC.
SKRIPT = 'mkdir -p "$TMPDIR/daten" && printf %s "$TMPDIR" > "$MERK" && exit "$RC"'


@pytest.fixture
def linux(tmp_path, monkeypatch):
    monkeypatch.setattr(st.sys, "platform", "linux")
    monkeypatch.delenv("TMPDIR", raising=False)
    monkeypatch.setattr(st, "PLATZ_DIR", tmp_path / "plaetze")  # #6589: nicht die echten Plätze am Kern belegen
    merk = tmp_path / "tmpdir.txt"
    monkeypatch.setenv("MERK", str(merk))
    wd = tmp_path / "repo"
    wd.mkdir()
    conf = {"sub": "", "setup": "none", "cmd": ["sh", "-c", SKRIPT], "teile": 1}
    return wd, conf, merk, monkeypatch


@pytest.mark.parametrize("rc", [0, 3])
def test_rueckfall_ohne_tmpdir_laeuft_mit_eigenem_und_raeumt_auf(linux, rc):
    wd, conf, merk, monkeypatch = linux
    monkeypatch.setenv("RC", str(rc))
    assert st.run_local(wd, conf, [], 60) == rc
    tmp = Path(merk.read_text())
    assert tmp.name.startswith("studio-test-lokal-")
    assert not tmp.exists()  # nach dem Lauf weg


def test_eigenes_tmpdir_auch_wenn_der_pane_eins_hat(linux, tmp_path):
    """Ein vorhandenes TMPDIR des Panes wird nicht benutzt: Reste eines Laufs sollen nicht dort liegen bleiben."""
    wd, conf, merk, monkeypatch = linux
    pane = tmp_path / "pane-tmp"
    pane.mkdir()
    monkeypatch.setenv("TMPDIR", str(pane))
    monkeypatch.setenv("RC", "0")
    assert st.run_local(wd, conf, [], 60) == 0
    assert Path(merk.read_text()) != pane
    assert not (pane / "daten").exists()
