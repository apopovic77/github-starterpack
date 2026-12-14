"""Reste auf studio (#6698, Cloud-release 86d58c0cbafc, 14.12.2026).

Am echten Skript, mit einem privaten Heim je Test. Verwaiste Sperrdateien `ws/<name>.lock` und alte Reste in
`ci/tmp` gehen nach 3 Tagen; ein Lauf, der auf eine eben entfernte Sperrdatei wartet, sperrt die neue.
"""
import fcntl
import importlib.machinery
import importlib.util
import os
import stat
import threading
import time
from pathlib import Path

import pytest

HIER = Path(__file__).resolve().parent.parent
TAG = 86400


def _laden():
    lader = importlib.machinery.SourceFileLoader("studio_ci_reste", str(HIER / "studio-ci"))
    spec = importlib.util.spec_from_loader("studio_ci_reste", lader)
    modul = importlib.util.module_from_spec(spec)
    lader.exec_module(modul)
    return modul


@pytest.fixture
def ci(tmp_path, monkeypatch):
    m = _laden()
    home = tmp_path / "home"
    for name, pfad in {"HOME": home, "CI": home / "ci", "WS": home / "ci" / "ws", "CACHE": home / "ci" / "cache",
                       "RUNS": home / "ci" / "runs", "SLOTS": home / "ci" / "slots"}.items():
        monkeypatch.setattr(m, name, pfad, raising=False)
    if hasattr(m, "GENUTZT"):
        monkeypatch.setattr(m, "GENUTZT", home / "ci" / "ws-genutzt")
    monkeypatch.delenv("STUDIO_CI_WS_GB", raising=False)
    m.ensure_dirs()
    (m.CI / "tmp").mkdir()
    yield m
    for wurzel, ordner, _ in os.walk(home):          # Gegenprobe: alte Fassung lässt geschützte Ordner stehen
        for name in ordner:
            q = os.path.join(wurzel, name)
            if not os.path.islink(q):
                os.chmod(q, stat.S_IRWXU)


def _marken(m) -> Path:
    return m._genutzt_pfad() if hasattr(m, "_genutzt_pfad") else m.GENUTZT


def _alt(pfad: Path, sekunden: float):
    t = time.time() - sekunden
    os.utime(pfad, (t, t), follow_symlinks=False)


def _sperre(m, name, alter_s):
    p = m.WS / f"{name}.lock"
    p.write_bytes(b"")
    _alt(p, alter_s)
    return p


def _bereich(m, name, alter_s):
    d = m.WS / name
    (d / "src").mkdir(parents=True)
    _alt(d / "src", alter_s)
    _alt(d, alter_s)
    return d


# ── verwaiste Sperrdateien ──────────────────────────────────────────────────────────────────────────────────────

def test_verwaiste_alte_sperre_geht(ci):
    p = _sperre(ci, "Cloud-worker2-wt-1", 4 * TAG)
    assert ci.cmd_aufraeumen([]) == 0
    assert not p.exists()
    assert not (_marken(ci) / "Cloud-worker2-wt-1").exists()   # die Marke dazu räumt _marken_putzen


def test_sperre_mit_arbeitsbereich_bleibt(ci):
    _bereich(ci, "agent-wt-1", 1 * TAG)
    p = _sperre(ci, "agent-wt-1", 4 * TAG)
    assert ci.cmd_aufraeumen([]) == 0
    assert p.exists()


def test_frische_verwaiste_sperre_bleibt(ci):
    p = _sperre(ci, "agent-wt-2", 1 * TAG)
    assert ci.cmd_aufraeumen([]) == 0
    assert p.exists()


def test_fremde_namen_bleiben(ci, tmp_path):
    fremd = ci.WS / "-nicht-erlaubt.lock"
    fremd.write_bytes(b"")
    _alt(fremd, 4 * TAG)
    ziel = tmp_path / "ziel.txt"
    ziel.write_text("bleibt")
    link = ci.WS / "linkname.lock"
    link.symlink_to(ziel)
    _alt(link, 4 * TAG)
    assert ci.cmd_aufraeumen([]) == 0
    assert fremd.exists() and link.is_symlink() and ziel.read_text() == "bleibt"


def test_gehaltene_marke_schuetzt_sperre(ci):
    p = _sperre(ci, "agent-wt-3", 4 * TAG)
    fd = ci._marke("agent-wt-3", fcntl.LOCK_SH)
    try:
        assert ci.cmd_aufraeumen([]) == 0
        assert p.exists()
    finally:
        os.close(fd)


def test_arbeitsbereich_und_sperre_in_einem_lauf(ci):
    d = _bereich(ci, "agent-wt-4", 4 * TAG)
    p = _sperre(ci, "agent-wt-4", 4 * TAG)
    assert ci.cmd_aufraeumen([]) == 0
    assert not d.exists() and not p.exists()


def test_wartender_lock_sperrt_neue_datei(ci, monkeypatch):
    """Entfernt der Aufräumer die Sperrdatei, nachdem ein Lauf sie geöffnet hat, darf der Lauf nicht die alte,
    gelöschte Datei sperren: sonst käme ein zweiter Lauf über die neue Datei gleichzeitig hinein. Synchronisiert
    direkt vor dem ersten flock des Laufs (ReviewCodex H1)."""
    pfad = ci.WS / "agent-wt-5.lock"
    halter = open(pfad, "w")
    fcntl.flock(halter, fcntl.LOCK_EX)
    echt = fcntl.flock
    geoeffnet = threading.Event()
    ergebnis = {}

    def flock(fd, art):
        if threading.current_thread().name == "lauf" and not geoeffnet.is_set():
            geoeffnet.set()
        return echt(fd, art)

    monkeypatch.setattr(ci.fcntl, "flock", flock)

    def lauf():
        with ci.Lock(pfad) as sperre:
            offen = sperre.fd if hasattr(sperre, "fd") else sperre.fh.fileno()
            ergebnis["offen"] = os.fstat(offen).st_ino
            try:
                ergebnis["pfad"] = os.stat(pfad).st_ino
            except FileNotFoundError:
                ergebnis["pfad"] = None

    t = threading.Thread(target=lauf, name="lauf")
    t.start()
    assert geoeffnet.wait(5)                         # der Lauf hält die alte Datei offen
    pfad.unlink()
    echt(halter, fcntl.LOCK_UN)
    halter.close()
    t.join(5)
    assert not t.is_alive()
    assert ergebnis["pfad"] is not None and ergebnis["offen"] == ergebnis["pfad"]


def _lock_in_faden(ci, pfad):
    """Lock in einem Faden, damit eine alte Fassung, die an einer FIFO hängt, den Test nicht anhält."""
    ergebnis = {}

    def lauf():
        try:
            with ci.Lock(pfad):
                ergebnis["gesperrt"] = True
        except OSError as e:
            ergebnis["fehler"] = e

    t = threading.Thread(target=lauf, daemon=True)
    t.start()
    t.join(3)
    return t, ergebnis


def test_lock_folgt_keinem_link_und_kuerzt_nicht(ci, tmp_path):
    ziel = tmp_path / "fremd.txt"
    ziel.write_text("abc")
    pfad = ci.WS / "agent-wt-6.lock"
    pfad.symlink_to(ziel)
    t, ergebnis = _lock_in_faden(ci, pfad)
    assert not t.is_alive()                          # keine Schleife am festen Link
    assert "fehler" in ergebnis and ziel.read_text() == "abc"


def test_lock_lehnt_hardlink_ab(ci, tmp_path):
    fremd = tmp_path / "fremd.txt"
    fremd.write_text("abc")
    pfad = ci.WS / "agent-wt-7.lock"
    os.link(fremd, pfad)
    t, ergebnis = _lock_in_faden(ci, pfad)
    assert not t.is_alive() and "fehler" in ergebnis and fremd.read_text() == "abc"


def test_lock_haengt_nicht_an_fifo(ci):
    pfad = ci.WS / "agent-wt-8.lock"
    os.mkfifo(pfad)
    t, ergebnis = _lock_in_faden(ci, pfad)
    if t.is_alive():                                 # alte Fassung: open(..., "w") wartet auf einen Leser
        os.close(os.open(pfad, os.O_RDONLY | os.O_NONBLOCK))
        t.join(3)
    assert "fehler" in ergebnis and "gesperrt" not in ergebnis


def test_name_mit_zeilenende_bleibt(ci):
    p = ci.WS / "agent-wt-9\n.lock"
    p.write_bytes(b"")
    _alt(p, 4 * TAG)
    assert ci.cmd_aufraeumen([]) == 0
    assert p.exists()


def test_lesefehler_am_arbeitsbereich_loescht_nicht(ci, monkeypatch, capsys):
    p = _sperre(ci, "agent-wt-10", 4 * TAG)
    bereich = str(ci.WS / "agent-wt-10")
    echt = os.lstat

    def lstat(pfad, *a, **k):
        if str(pfad) == bereich:
            raise OSError(5, "Eingabe-/Ausgabefehler")
        return echt(pfad, *a, **k)

    with monkeypatch.context() as mp:                # nicht undo(): das nähme auch die Pfade der Fixture zurück
        mp.setattr(ci.os, "lstat", lstat)
        rc = ci.cmd_aufraeumen([])
    assert rc == 1 and p.exists()
    assert "agent-wt-10.lock" in capsys.readouterr().err


# ── ci/tmp ──────────────────────────────────────────────────────────────────────────────────────────────────────

def _tmp(m) -> Path:
    return m.CI / "tmp"


def test_alte_laufordner_und_dateien_gehen(ci):
    alt = _tmp(ci) / "20261204-133133-414a63"
    (alt / "daten").mkdir(parents=True)
    (alt / "daten" / "x.db").write_bytes(b"x" * 1000)
    _alt(alt, 10 * TAG)
    neu = _tmp(ci) / "20261214-190000-aaaaaa"
    neu.mkdir()
    _alt(neu, 1 * TAG)
    lose = _tmp(ci) / "c3_approval_m5aso_e2.db"
    lose.write_bytes(b"x")
    _alt(lose, 19 * TAG)
    assert ci.cmd_aufraeumen([]) == 0
    assert not alt.exists() and not lose.exists() and neu.exists()


def test_kein_xdg_bleibt(ci):
    xdg = _tmp(ci) / "kein-xdg"
    xdg.mkdir()
    _alt(xdg, 30 * TAG)
    assert ci.cmd_aufraeumen([]) == 0
    assert xdg.is_dir()


def test_geschuetzte_testreste_gehen(ci):
    alt = _tmp(ci) / "pytest-of-agentos-ci"
    nur_lesen = alt / "pytest-1" / "nur-lesen"
    nur_lesen.mkdir(parents=True)
    (nur_lesen / "f.txt").write_text("x")
    gesperrt = alt / "pytest-1" / "gesperrt"
    gesperrt.mkdir()
    (gesperrt / "g.txt").write_text("x")
    os.chmod(nur_lesen, stat.S_IRUSR | stat.S_IXUSR)
    os.chmod(gesperrt, 0)
    _alt(alt, 19 * TAG)
    assert ci.cmd_aufraeumen([]) == 0
    assert not alt.exists()


def test_link_in_tmp_folgt_nicht(ci, tmp_path):
    draussen = tmp_path / "draussen"
    draussen.mkdir()
    (draussen / "wichtig.txt").write_text("bleibt")
    link = _tmp(ci) / "20261201-000000-bbbbbb"
    link.symlink_to(draussen)
    _alt(link, 10 * TAG)
    assert ci.cmd_aufraeumen([]) == 0
    assert not os.path.lexists(link)
    assert (draussen / "wichtig.txt").read_text() == "bleibt"


def test_tmp_als_link_loescht_nichts(ci, tmp_path, capsys):
    draussen = tmp_path / "anderswo"
    draussen.mkdir()
    alt = draussen / "20261201-000000-cccccc"
    alt.mkdir()
    _alt(alt, 10 * TAG)
    _tmp(ci).rmdir()
    _tmp(ci).symlink_to(draussen)
    assert ci.cmd_aufraeumen([]) == 1
    assert alt.is_dir()
    assert "tmp ist kein Ordner" in capsys.readouterr().err


def test_frischer_ersatz_bleibt(ci, monkeypatch):
    """Zwischen Prüfung und Löschen ersetzt jemand einen alten Eintrag durch einen frischen gleichen Namens: der
    frische bleibt (ReviewCodex M2)."""
    name = "20261201-000000-dddddd"
    alt = _tmp(ci) / name
    alt.mkdir()
    _alt(alt, 10 * TAG)
    echt = os.rename
    getauscht = []

    def rename(src, dst, *a, **k):
        if src == name and not getauscht:
            getauscht.append(1)
            echt(alt, _tmp(ci).parent / "anderswo")
            alt.mkdir()
            (alt / "neu.txt").write_text("frisch")
        return echt(src, dst, *a, **k)

    with monkeypatch.context() as mp:
        mp.setattr(ci.os, "rename", rename)
        assert ci.cmd_aufraeumen([]) == 0
    assert getauscht and (alt / "neu.txt").read_text() == "frisch"


def test_tmp_getauscht_nach_dem_oeffnen(ci, monkeypatch, tmp_path):
    """Wird `tmp` nach dem Öffnen gegen einen Link getauscht, löscht der Aufräumer nur im gebundenen Ordner."""
    draussen = tmp_path / "draussen"
    draussen.mkdir()
    fremd = draussen / "20261201-000000-eeeeee"
    fremd.mkdir()
    (fremd / "wichtig.txt").write_text("bleibt")
    _alt(fremd, 10 * TAG)
    eigen = _tmp(ci) / "20261201-000000-eeeeee"
    eigen.mkdir()
    _alt(eigen, 10 * TAG)
    echt = os.scandir
    getauscht = []

    def scandir(arg=".", *a, **k):
        if isinstance(arg, int) and not getauscht:
            getauscht.append(1)
            echt_rename = os.rename
            echt_rename(_tmp(ci), _tmp(ci).parent / "tmp-gebunden")
            _tmp(ci).symlink_to(draussen)
        return echt(arg, *a, **k)

    with monkeypatch.context() as mp:
        mp.setattr(ci.os, "scandir", scandir)
        ci.cmd_aufraeumen([])
    assert (fremd / "wichtig.txt").read_text() == "bleibt"
    assert not (_tmp(ci).parent / "tmp-gebunden" / "20261201-000000-eeeeee").exists()
