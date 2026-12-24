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

    # #8274: Ein Aufräumtest beendet nie echte Prozesse. Am 23.12.2026 lief hier eine Regel mit der echten Prozessliste
    # und beendete am Kern den tmux-Server und alle älteren Dienste von alex.
    def verboten(*a, **k):
        raise AssertionError("Aufräumtest wollte ein echtes Signal schicken")
    monkeypatch.setattr(m.os, "kill", verboten)
    monkeypatch.setattr(m.os, "killpg", verboten)
    if hasattr(m, "_klon_ordner"):                   # nie der echte Chrome-Ordner; `klone` setzt einen eigenen
        monkeypatch.setattr(m, "_klon_ordner_echt", m._klon_ordner, raising=False)
        monkeypatch.setattr(m, "_klon_ordner", lambda: None)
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


def test_schreibgeschuetzte_testreste_gehen(ci):
    alt = _tmp(ci) / "pytest-of-agentos-ci"
    nur_lesen = alt / "pytest-1" / "nur-lesen"
    nur_lesen.mkdir(parents=True)
    (nur_lesen / "f.txt").write_text("x")
    os.chmod(nur_lesen, stat.S_IRUSR | stat.S_IXUSR)
    os.chmod(alt / "pytest-1", stat.S_IRUSR | stat.S_IXUSR)
    _alt(alt, 19 * TAG)
    assert ci.cmd_aufraeumen([]) == 0
    assert not alt.exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root liest auch Modus 000")
@pytest.mark.parametrize("modus", [0, 0o300, 0o400, 0o100])
def test_eigener_ordner_ohne_leserecht_geht(ci, modus):
    """#8184: Tests legen absichtlich Ordner mit Modus 000 bzw. 300 an. Bis dahin blieben sie stehen (#6698 M2b), und das
    Aufräumen endete jede Nacht mit rc 1; ein echter Fehler fiel nicht auf."""
    alt = _tmp(ci) / "20261201-000000-ffffff"
    gesperrt = alt / "bots" / "U-777"
    gesperrt.mkdir(parents=True)
    (gesperrt / "g.txt").write_text("x")
    os.chmod(gesperrt, modus)
    _alt(alt, 10 * TAG)
    assert ci.cmd_aufraeumen([]) == 0
    assert not alt.exists() and _beiseite(ci) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root liest auch Modus 000")
def test_unlesbarer_ordner_eines_anderen_bleibt(ci, monkeypatch, capsys):
    alt = _tmp(ci) / "20261201-000000-ffffff"
    gesperrt = alt / "gesperrt"
    gesperrt.mkdir(parents=True)
    os.chmod(gesperrt, 0)
    _alt(alt, 10 * TAG)
    echt = os.geteuid()
    with monkeypatch.context() as mp:
        mp.setattr(ci.os, "geteuid", lambda: echt + 1)                 # der Ordner gehört dann nicht „mir“
        rc = ci.cmd_aufraeumen([])
    assert rc == 1
    [rest] = _beiseite(ci)
    assert stat.S_IMODE((rest / "gesperrt").stat().st_mode) == 0
    assert "PermissionError" in capsys.readouterr().err
    os.chmod(rest / "gesperrt", stat.S_IRWXU)


@pytest.mark.skipif(os.geteuid() == 0, reason="root liest auch Modus 000")
def test_verweis_statt_gesperrtem_ordner_aendert_kein_ziel(ci, tmp_path):
    """Wird der geprüfte Ordner vor dem Ändern der Rechte gegen einen Verweis getauscht, bleibt das Ziel, wie es ist."""
    ziel = tmp_path / "ziel"
    ziel.mkdir()
    os.chmod(ziel, 0o500)
    eltern = _tmp(ci) / "eltern"
    (eltern / "g").mkdir(parents=True)
    st = os.lstat(eltern / "g")
    (eltern / "g").rmdir()
    (eltern / "g").symlink_to(ziel)
    dfd = os.open(eltern, os.O_RDONLY)
    try:
        with pytest.raises(OSError):
            ci._weg_relativ(dfd, "g", st)
    finally:
        os.close(dfd)
    assert stat.S_IMODE(ziel.stat().st_mode) == 0o500


# ── Chrome-Kopien (#8184) ─────────────────────────────────────────────────────────

@pytest.fixture
def klone(ci, tmp_path, monkeypatch):
    ordner = tmp_path / "X" / "com.google.Chrome.code_sign_clone"
    ordner.mkdir(parents=True)
    monkeypatch.setattr(ci, "_klon_ordner", lambda: ordner)

    def neu(name, alter):
        d = ordner / name
        (d / "Google Chrome.app" / "Contents").mkdir(parents=True)
        (d / "Google Chrome.app" / "Contents" / "x").write_text("x")
        _alt(d, alter)
        return d
    return neu


def test_ohne_o_path_aendert_chmod_nur_den_geprueften_ordner(ci, tmp_path, monkeypatch):
    """43917: macOS hat kein O_PATH. Früher ging chmod über den Namen, dort konnte inzwischen eine Datei liegen.
    `/.vol/<dev>/<ino>` gibt es nur auf macOS, deshalb löst der Test es hier selbst auf."""
    monkeypatch.delattr(ci.os, "O_PATH", raising=False)
    gesperrt = tmp_path / "x"
    gesperrt.mkdir()
    gesperrt.chmod(0)
    st = os.lstat(gesperrt)
    beiseite = tmp_path / "x-alt"
    gesperrt.rename(beiseite)
    gesperrt.write_text("eine andere Datei")
    gesperrt.chmod(0o640)
    echt_chmod, echt_open, ziele = os.chmod, os.open, []

    def chmod(pfad, modus, **k):
        ziele.append(str(pfad))
        assert str(pfad) == f"/.vol/{st.st_dev}/{st.st_ino}"
        echt_chmod(beiseite, modus)

    def oeffnen(name, flags, *a, **k):
        if len(ziele) == 0 and name == "x":
            raise PermissionError(13, "kein Leserecht")
        return echt_open(name, flags, *a, **k)
    dfd = echt_open(str(tmp_path), os.O_RDONLY)
    try:
        with monkeypatch.context() as mp:
            mp.setattr(ci.os, "chmod", chmod)
            mp.setattr(ci.os, "open", oeffnen)
            with pytest.raises(OSError):                # unter dem Namen liegt kein Ordner mehr
                ci._eigenen_oeffnen(dfd, "x", st)
    finally:
        os.close(dfd)
    assert len(ziele) == 1
    assert stat.S_IMODE(os.lstat(gesperrt).st_mode) == 0o640 and stat.S_IMODE(os.lstat(beiseite).st_mode) == 0o700


def test_mit_umgebogenem_home_nie_der_echte_chrome_ordner(ci, monkeypatch, tmp_path):
    """Fund Cloud-worker2: confstr liefert den Temp-Ordner des Benutzers, auch wenn ein Test HOME umsetzt. Der Aufräumtest
    hätte auf studio die echten Kopien gelöscht."""
    import types
    monkeypatch.setattr(ci.sys, "platform", "darwin")
    monkeypatch.setattr(ci.os, "confstr", lambda n: str(tmp_path / "echt" / "T"))
    monkeypatch.setattr(ci, "HOME", tmp_path / "test-heim")
    monkeypatch.setattr(ci.pwd, "getpwuid", lambda u: types.SimpleNamespace(pw_dir=str(tmp_path / "heim")))
    assert ci._klon_ordner_echt() is None
    monkeypatch.setattr(ci, "HOME", tmp_path / "heim")
    assert ci._klon_ordner_echt() == tmp_path / "echt" / "X" / "com.google.Chrome.code_sign_clone"


def test_alte_chrome_kopien_gehen_frische_und_fremde_bleiben(ci, klone, tmp_path, capsys):
    alt, frisch = klone("code_sign_clone.H9WdtH", 2 * TAG), klone("code_sign_clone.rX8pbR", TAG / 2)
    andere = klone("etwas-anderes", 9 * TAG)
    ziel = tmp_path / "ziel"
    ziel.mkdir()
    verweis = alt.parent / "code_sign_clone.aaaaaa"
    verweis.symlink_to(ziel)
    _alt(verweis, 9 * TAG)
    assert ci.cmd_aufraeumen([]) == 0
    assert not alt.exists() and frisch.exists() and andere.exists() and verweis.is_symlink() and ziel.exists()
    assert "aufgeräumt: 1" in capsys.readouterr().out


@pytest.mark.parametrize("grenze, wert, bleiben", [("KLON_ZEIT_S", 0, 3), ("KLON_HOECHSTENS", 2, 1)])
def test_chrome_kopien_enden_an_der_grenze_des_laufs(ci, klone, monkeypatch, capsys, grenze, wert, bleiben):
    kopien = [klone(f"code_sign_clone.AAAAA{i}", 2 * TAG) for i in range(3)]
    monkeypatch.setattr(ci, grenze, wert)
    assert ci.cmd_aufraeumen([]) == 0
    assert sum(k.exists() for k in kopien) == bleiben and "Grenze des Laufs" in capsys.readouterr().out


def test_chrome_kopien_gescheiterte_versuche_zaehlen_mit(ci, klone, monkeypatch, capsys):
    """Zweitprüfung Cloud-worker2: Gezählt wurden nur Erfolge, bei lauter Fehlern lief der Aufräumer durch alle Kopien."""
    for i in range(4):
        klone(f"code_sign_clone.AAAAA{i}", 2 * TAG)
    monkeypatch.setattr(ci, "KLON_HOECHSTENS", 2)
    versucht = []

    def scheitert(dfd, name, st, frist=None):
        versucht.append(name)
        raise PermissionError(13, "nein")
    monkeypatch.setattr(ci, "_weg_relativ", scheitert)
    assert ci.cmd_aufraeumen([]) == 1
    assert len(versucht) == 2 and "Grenze des Laufs" in capsys.readouterr().out


def test_chrome_kopien_frist_gilt_auch_mitten_im_baum(ci, klone, monkeypatch, capsys):
    kopie = klone("code_sign_clone.AAAAAA", 2 * TAG)
    for i in range(20):
        (kopie / f"datei{i:02}").write_text("x")
    _alt(kopie, 2 * TAG)
    zweite = klone("code_sign_clone.BBBBBB", 2 * TAG)
    uhr = {"t": 0.0}
    monkeypatch.setattr(ci.time, "monotonic", lambda: uhr["t"])
    monkeypatch.setattr(ci, "KLON_ZEIT_S", 5)
    echt = os.unlink

    def unlink(*a, **k):
        uhr["t"] += 1.0                             # jede Datei dauert eine Sekunde
        return echt(*a, **k)
    monkeypatch.setattr(ci.os, "unlink", unlink)
    assert ci.cmd_aufraeumen([]) == 0               # Zeitgrenze ist kein Fehler
    uebrig = sum(1 for _, _, d in os.walk(kopie) for _ in d)
    assert kopie.exists() and uebrig == 21 - 5 and zweite.exists()
    assert "Grenze des Laufs" in capsys.readouterr().out


def test_chrome_kopien_frist_gilt_vor_rmdir_auf_dem_rueckweg(ci, klone, monkeypatch, capsys):
    """43909 M2: Lief die Frist beim letzten unlink ab, gingen auf dem Rückweg noch alle Ordner."""
    kopie = klone("code_sign_clone.AAAAAA", 2 * TAG)            # eine Datei, drei Ordner
    uhr = {"t": 0.0}
    monkeypatch.setattr(ci.time, "monotonic", lambda: uhr["t"])
    monkeypatch.setattr(ci, "KLON_ZEIT_S", 5)
    echt = os.unlink

    def unlink(*a, **k):
        echt(*a, **k)
        uhr["t"] = 9.0
    monkeypatch.setattr(ci.os, "unlink", unlink)
    assert ci.cmd_aufraeumen([]) == 0
    assert (kopie / "Google Chrome.app" / "Contents").is_dir()
    assert not (kopie / "Google Chrome.app" / "Contents" / "x").exists()


def test_chrome_kopien_frist_gilt_beim_einsammeln(ci, klone, monkeypatch):
    kopie = klone("code_sign_clone.AAAAAA", 2 * TAG)
    for i in range(5):
        (kopie / f"d{i}").write_text("x")
    _alt(kopie, 2 * TAG)
    uhr = {"t": 0.0}
    monkeypatch.setattr(ci.time, "monotonic", lambda: uhr["t"])
    monkeypatch.setattr(ci, "KLON_ZEIT_S", 5)
    echt, gelesen = os.scandir, []

    class Langsam:
        def __init__(self, it):
            self._it = it

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self._it.close()

        def __iter__(self):
            for e in self._it:
                uhr["t"] += 3.0
                gelesen.append(e.name)
                yield e
    basis = kopie.stat()

    def scandir(ziel="."):
        it = echt(ziel)
        if isinstance(ziel, int) and os.fstat(ziel).st_ino == basis.st_ino:
            return Langsam(it)
        return it
    monkeypatch.setattr(ci.os, "scandir", scandir)
    assert ci.cmd_aufraeumen([]) == 0
    assert len(gelesen) == 2 and len(list(kopie.iterdir())) == 6      # nichts gelöscht, Lesen abgebrochen


def test_lesefehler_in_tmp_raeumt_den_rest(ci, monkeypatch, capsys):
    kaputt = _tmp(ci) / "20261201-000000-aaaaa1"
    kaputt.mkdir()
    _alt(kaputt, 10 * TAG)
    weiter = _tmp(ci) / "20261201-000000-aaaaa2"
    weiter.mkdir()
    _alt(weiter, 10 * TAG)
    echt = os.stat

    def stat_(pfad, *a, **k):
        if pfad == kaputt.name and k.get("dir_fd") is not None:
            raise OSError(5, "Eingabe-/Ausgabefehler")
        return echt(pfad, *a, **k)

    with monkeypatch.context() as mp:
        mp.setattr(ci.os, "stat", stat_)
        rc = ci.cmd_aufraeumen([])
    assert rc == 1 and kaputt.exists() and not weiter.exists()
    assert "aufgeräumt:" in capsys.readouterr().out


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


def _ersatz_beim_beiseitelegen(ci, mp, name, ersatz, danach=None):
    """Ersetzt den alten Eintrag `name` unmittelbar vor dem Beiseitelegen durch `ersatz()`; `danach()` läuft direkt
    nach dem Beiseitelegen (etwa: ein Dritter belegt den Namen)."""
    echt = os.rename
    getauscht = []

    def rename(src, dst, *a, **k):
        if src == name and not getauscht:
            getauscht.append(1)
            echt(_tmp(ci) / name, _tmp(ci).parent / "anderswo")
            ersatz()
            erg = echt(src, dst, *a, **k)
            if danach:
                danach()
            return erg
        return echt(src, dst, *a, **k)

    mp.setattr(ci.os, "rename", rename)
    return getauscht


def _beiseite(ci):
    return [p for p in _tmp(ci).iterdir() if p.name.startswith(".studio-ci-weg-")]


def test_frische_datei_kommt_zurueck(ci, monkeypatch):
    """Frischer Ersatz unter dem Namen eines alten Eintrags bleibt (ReviewCodex 30748 M2)."""
    name = "c3_approval_alt.db"
    (_tmp(ci) / name).write_text("alt")
    _alt(_tmp(ci) / name, 10 * TAG)
    with monkeypatch.context() as mp:
        getauscht = _ersatz_beim_beiseitelegen(ci, mp, name, lambda: (_tmp(ci) / name).write_text("frisch"))
        rc = ci.cmd_aufraeumen([])
    assert getauscht and rc == 0
    assert (_tmp(ci) / name).read_text() == "frisch" and not _beiseite(ci)


def test_zuruecklegen_ersetzt_nichts(ci, monkeypatch, capsys):
    """Belegt ein Dritter den Namen, bevor der frische Eintrag zurückkommt, bleiben beide (ReviewCodex 30752 M2a)."""
    name = "c3_approval_alt2.db"
    (_tmp(ci) / name).write_text("alt")
    _alt(_tmp(ci) / name, 10 * TAG)
    with monkeypatch.context() as mp:
        getauscht = _ersatz_beim_beiseitelegen(ci, mp, name, lambda: (_tmp(ci) / name).write_text("B"),
                                               danach=lambda: (_tmp(ci) / name).write_text("C"))
        rc = ci.cmd_aufraeumen([])
    assert getauscht and rc == 1
    assert (_tmp(ci) / name).read_text() == "C"
    assert [p.read_text() for p in _beiseite(ci)] == ["B"]
    assert "frischer Eintrag liegt unter tmp/.studio-ci-weg-" in capsys.readouterr().err


def test_frischer_ordner_bleibt_erhalten(ci, monkeypatch, capsys):
    """Einen Ordner kann nichts ersetzungsfrei zurücklegen: Er bleibt beiseite erhalten und wird gemeldet."""
    name = "20261201-000000-dddddd"
    (_tmp(ci) / name).mkdir()
    _alt(_tmp(ci) / name, 10 * TAG)

    def frisch():
        (_tmp(ci) / name).mkdir()
        (_tmp(ci) / name / "neu.txt").write_text("frisch")

    with monkeypatch.context() as mp:
        getauscht = _ersatz_beim_beiseitelegen(ci, mp, name, frisch)
        rc = ci.cmd_aufraeumen([])
    assert getauscht and rc == 1
    assert [(p / "neu.txt").read_text() for p in _beiseite(ci)] == ["frisch"]
    assert "frischer Eintrag liegt unter tmp/.studio-ci-weg-" in capsys.readouterr().err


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


# ── Absturzberichte von Chrome (#8184) ────────────────────────────────────────────

@pytest.fixture
def ablage(ci, tmp_path, monkeypatch):
    heim = tmp_path / "chrome-heim"
    heim.mkdir()
    monkeypatch.setattr(ci, "_absturz_heim", lambda: heim)
    return heim / "Library" / "Application Support" / "Google" / "Chrome" / "Crashpad"


@pytest.fixture
def berichte(ablage):

    def neu(name, alter):
        d = ablage / name
        d.parent.mkdir(parents=True, exist_ok=True)
        d.write_text("bericht")
        _alt(d, alter)
        return d
    return neu


def test_alte_absturzberichte_gehen_frische_und_anderes_bleiben(ci, ablage, berichte, tmp_path, capsys):
    weg = [berichte(f"{o}/a{e}", 2 * TAG) for o in ("completed", "new", "pending") for e in (".dmp", ".meta")]
    bleibt = [berichte("completed/frisch.dmp", TAG / 2), berichte("settings.dat", 90 * TAG),
              berichte("completed/notiz.txt", 90 * TAG), berichte("attachments/x.dmp", 90 * TAG)]
    ziel = tmp_path / "ziel.dmp"
    ziel.write_text("fremd")
    verweis = ablage / "completed" / "verweis.dmp"
    verweis.symlink_to(ziel)
    os.utime(verweis, (time.time() - 9 * TAG,) * 2, follow_symlinks=False)
    ordner = ablage / "completed" / "ordner.dmp"
    ordner.mkdir()
    _alt(ordner, 9 * TAG)
    assert ci.cmd_aufraeumen([]) == 0
    assert not any(p.exists() for p in weg) and all(p.exists() for p in bleibt)
    assert verweis.is_symlink() and ziel.exists() and ordner.is_dir()
    assert "aufgeräumt: 6" in capsys.readouterr().out


@pytest.mark.parametrize("teil", ["Library", "Application Support", "Google", "Chrome", "Crashpad", "completed"])
def test_absturzberichte_nie_ueber_einen_link(ci, ablage, berichte, tmp_path, teil):
    """45147 M1: Ein Link irgendwo im Pfad, nicht nur am Ende, führte den Aufräumer in einen fremden Ordner."""
    bericht = berichte("completed/x.dmp", 9 * TAG)
    ort = next(p for p in bericht.parents if p.name == teil)
    draussen = tmp_path / "draussen"
    ort.rename(draussen)
    ort.symlink_to(draussen)
    assert bericht.exists()                              # über den Link erreichbar
    assert ci.cmd_aufraeumen([]) == 1                    # gemeldet, nicht verfolgt
    assert bericht.exists()


def test_absturzberichte_andere_ordner_gehen_trotz_link(ci, ablage, berichte, tmp_path):
    neu = berichte("new/a.dmp", 2 * TAG)
    (tmp_path / "fremd").mkdir()
    (ablage / "completed").symlink_to(tmp_path / "fremd")
    assert ci.cmd_aufraeumen([]) == 1 and not neu.exists()


def test_absturzberichte_ohne_ablage_und_mit_zeitgrenze(ci, berichte, monkeypatch, capsys):
    assert ci.cmd_aufraeumen([]) == 0                    # Ordner fehlt: nichts zu tun
    alt = berichte("completed/a.dmp", 2 * TAG)
    monkeypatch.setattr(ci, "ABSTURZ_ZEIT_S", 0)
    assert ci.cmd_aufraeumen([]) == 0
    assert alt.exists() and "absturzberichte: Grenze" in capsys.readouterr().out


def test_absturzberichte_frist_gilt_schon_beim_einlesen(ci, ablage, berichte, monkeypatch, capsys):
    """45147 M3: Ohne passende Endung prüfte der Aufräumer die Frist nie und las alle Ordner."""
    for unter in ("completed", "new", "pending"):
        berichte(f"{unter}/settings.dat", 9 * TAG)
    uhr, gelesen, echt = {"t": 0.0}, [], os.scandir
    monkeypatch.setattr(ci.time, "monotonic", lambda: uhr["t"])

    def scandir(ziel):
        if isinstance(ziel, int) and os.path.samestat(os.fstat(ziel), os.stat(ablage / "completed")):
            uhr["t"] = 61.0
        if isinstance(ziel, int):
            gelesen.append(os.fstat(ziel).st_ino)
        return echt(ziel)
    monkeypatch.setattr(ci.os, "scandir", scandir)
    fehler = []
    assert ci._abstuerze_putzen(fehler) == 0 and not fehler
    assert gelesen == [(ablage / "completed").stat().st_ino]
    assert "absturzberichte: Grenze" in capsys.readouterr().out


def test_absturzberichte_mit_umgebogenem_home_nie_die_echten(ci, monkeypatch, tmp_path):
    import types
    monkeypatch.setattr(ci.sys, "platform", "darwin")
    monkeypatch.setattr(ci.pwd, "getpwuid", lambda u: types.SimpleNamespace(pw_dir=str(tmp_path / "heim")))
    monkeypatch.setattr(ci, "HOME", tmp_path / "test-heim")
    assert ci._absturz_heim() is None
    (tmp_path / "heim").mkdir()
    (tmp_path / "test-heim").symlink_to(tmp_path / "heim")   # 45147 M2: Link auf das echte Heim ist umgesetzt
    monkeypatch.setattr(ci.os, "confstr", lambda n: str(tmp_path / "echt" / "T"))
    assert ci._absturz_heim() is None and ci._klon_ordner_echt() is None
    monkeypatch.setattr(ci, "HOME", tmp_path / "heim")
    assert ci._absturz_heim() == tmp_path / "heim"
