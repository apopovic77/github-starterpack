"""Aufräumen auf studio (Cloud-release 0db191d8, studio-Systemplatte 14.12.2026).

Am echten Skript, mit einem privaten Heim je Test. Arbeitsbereiche und Läufe gehen nach 3 Tagen ohne Nutzung, die
Nutzung steht als Marke außerhalb des Arbeitsbereichs, und über der Obergrenze gehen die am längsten ungenutzten.
"""
import fcntl
import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

HIER = Path(__file__).resolve().parent.parent
TAG = 86400


def _laden():
    lader = importlib.machinery.SourceFileLoader("studio_ci_platte", str(HIER / "studio-ci"))
    spec = importlib.util.spec_from_loader("studio_ci_platte", lader)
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
    if hasattr(m, "GENUTZT"):                    # ältere Fassung (Gegenprobe) mit fester Konstante
        monkeypatch.setattr(m, "GENUTZT", home / "ci" / "ws-genutzt")
    monkeypatch.delenv("STUDIO_CI_WS_GB", raising=False)
    monkeypatch.setattr(m, "VORRANG_DATEI", tmp_path / "takt" / "takt.lock")   # nie auf den echten Takt warten

    def verboten(*a, **k):                       # #8274: ein Aufräumtest schickt nie ein echtes Signal
        raise AssertionError("Aufräumtest wollte ein echtes Signal schicken")
    monkeypatch.setattr(m.os, "kill", verboten)
    monkeypatch.setattr(m.os, "killpg", verboten)
    if hasattr(m, "_klon_ordner"):               # nie der echte Chrome-Ordner auf studio (#8184)
        monkeypatch.setattr(m, "_klon_ordner", lambda: None)
    m.ensure_dirs()
    _marken(m).mkdir(parents=True, exist_ok=True)
    return m


def _marken(m) -> Path:
    return m._genutzt_pfad() if hasattr(m, "_genutzt_pfad") else m.GENUTZT


def _alt(pfad: Path, sekunden: float):
    t = time.time() - sekunden
    os.utime(pfad, (t, t))


def _bereich(m, name, alter_s, mb=0, marke_s=None):
    d = m.WS / name
    (d / "src").mkdir(parents=True)
    (d / "src" / "a.py").write_bytes(os.urandom(mb * 1024 * 1024) if mb else b"x = 1\n")
    _alt(d / "src" / "a.py", alter_s)
    _alt(d / "src", alter_s)
    _alt(d, alter_s)
    if marke_s is not None:
        marke = _marken(m) / name
        marke.write_bytes(b"1")                  # Nutzung: Marke mit Inhalt, wie genutzt() sie schreibt
        _alt(marke, marke_s)
    return d


def test_arbeitsbereich_nach_drei_tagen_weg(ci):
    alt = _bereich(ci, "agent-wt-alt", 4 * TAG)
    neu = _bereich(ci, "agent-wt-neu", 2 * TAG)
    assert ci.cmd_aufraeumen([]) == 0
    assert not alt.exists() and neu.exists()


def test_laeufe_nach_drei_tagen_weg(ci):
    alt, neu = ci.RUNS / "20261210-100000-aaaaaa.log", ci.RUNS / "20261213-100000-bbbbbb.log"
    for p, s in ((alt, 4 * TAG), (neu, 1 * TAG)):
        p.write_text("x")
        _alt(p, s)
    assert ci.cmd_aufraeumen([]) == 0
    assert not alt.exists() and neu.exists()


def test_frische_marke_haelt_alten_ordner(ci):
    """rsync ändert tief im Baum, das mtime des Ordners bleibt alt. Die Marke zählt."""
    d = _bereich(ci, "agent-repo", 10 * TAG, marke_s=3600)
    assert ci.cmd_aufraeumen([]) == 0
    assert d.exists()


def test_sync_setzt_marke(ci, monkeypatch):
    class Exec(Exception):
        pass

    def kein_exec(*_a):
        raise Exec()
    monkeypatch.setattr(ci.os, "execv", kein_exec)
    monkeypatch.setattr(ci, "first_existing", lambda _p: "/usr/bin/rsync")
    monkeypatch.chdir(ci.CI)                     # gate_rsync wechselt den Ordner; so kommt er zurück
    with pytest.raises(Exec):
        ci.gate_rsync(["--server", "-logDtprze.iLsfxCIvu", "--delete", ".", "ws/agent-neu"])
    marke = _marken(ci) / "agent-neu"
    assert marke.is_file() and time.time() - marke.stat().st_mtime < 60


def test_lauf_setzt_marke(ci):
    d = _bereich(ci, "agent-lauf", 5 * TAG)
    _alt(d, 5 * TAG)
    (_marken(ci) / "agent-lauf").write_bytes(b"1")
    _alt(_marken(ci) / "agent-lauf", 5 * TAG)
    with pytest.raises(SystemExit):              # Unterordner fehlt: Abbruch nach dem Festhalten der Nutzung
        ci.cmd_run(["agent-lauf", "fehlt", "none", "60", "10", "0", "--", "true"], False)
    assert time.time() - (_marken(ci) / "agent-lauf").stat().st_mtime < 60
    assert ci.cmd_aufraeumen([]) == 0
    assert d.exists()


def test_grenze_nimmt_die_aeltesten(ci, monkeypatch):
    monkeypatch.setattr(ci, "_ws_grenze", lambda: 0.0025, raising=False)        # 2,5 MB
    a = _bereich(ci, "a-alt", 2 * TAG, mb=1)
    b = _bereich(ci, "b-mittel", 1 * TAG, mb=1)
    c = _bereich(ci, "c-jung", 6 * 3600, mb=1)
    assert ci.cmd_aufraeumen([]) == 0
    assert not a.exists() and b.exists() and c.exists()
    assert not (_marken(ci) / "a-alt").exists()


def test_grenze_verschont_eben_genutzte(ci, monkeypatch):
    monkeypatch.setattr(ci, "_ws_grenze", lambda: 0.0001, raising=False)
    a = _bereich(ci, "a-alt", 3 * 3600, mb=1)
    b = _bereich(ci, "b-eben", 0, mb=1, marke_s=60)
    assert ci.cmd_aufraeumen([]) == 0
    assert not a.exists() and b.exists()


def test_loeschfehler_wird_gemeldet(ci, capsys):
    if os.geteuid() == 0:
        pytest.skip("root darf trotz fehlender Schreibrechte löschen")
    d = _bereich(ci, "agent-gesperrt", 4 * TAG)
    os.chmod(d / "src", 0o500)
    try:
        assert ci.cmd_aufraeumen([]) == 1
        assert "agent-gesperrt" in capsys.readouterr().err
    finally:
        os.chmod(d / "src", 0o700)


def test_verwaiste_marke_geht(ci):
    (_marken(ci) / "weg").touch()
    assert ci.cmd_aufraeumen([]) == 0
    assert not (_marken(ci) / "weg").exists()


def test_cache_bleibt_sieben_tage(ci):
    jung = ci.CACHE / "venv" / "h1"
    alt = ci.CACHE / "venv" / "h2"
    for d, s in ((jung, 6 * TAG), (alt, 8 * TAG)):
        d.mkdir(parents=True)
        _alt(d, s)
    assert ci.cmd_aufraeumen([]) == 0
    assert jung.exists() and not alt.exists()


# ---- #8184: Am 24.12.2026 löschte der Aufräumer die Umgebung einer laufenden Takt-Suite (Lauf 51524985158)


def _fertige_venv(ci, tmp_path, monkeypatch, alter_s):
    """Alte, fertig gebaute Umgebung, wie prepare_python sie für diesen Arbeitsbereich findet. Gebaut wird nichts."""
    arbeit = tmp_path / "arbeit"
    arbeit.mkdir()
    (arbeit / "requirements.txt").write_text("fastapi\n")

    def bauen(py, venv, *a, **k):
        venv.mkdir(parents=True)
        return True
    monkeypatch.setattr(ci, "build_venv", bauen)
    monkeypatch.setattr(ci, "pick_python", lambda *a: "/usr/bin/python3")

    def nehmen():
        with open(os.devnull, "w") as out:
            return Path(ci.prepare_python(arbeit, ["requirements.txt"], out)["VIRTUAL_ENV"])
    venv = nehmen()
    for fd in ci.__dict__.get("_CACHES_IN_NUTZUNG", []):
        os.close(fd)
    ci.__dict__.get("_CACHES_IN_NUTZUNG", []).clear()
    _alt(venv, alter_s)
    return venv, nehmen


def test_benutzte_aber_alte_umgebung_bleibt(ci, tmp_path, monkeypatch):
    venv, nehmen = _fertige_venv(ci, tmp_path, monkeypatch, 10 * TAG)
    assert nehmen() == venv                              # ein Lauf nimmt sie, gebaut am 14.12.
    assert ci.cmd_aufraeumen([]) == 0
    assert (venv / ".fertig").exists()


def test_umgebung_eines_laufenden_laufs_bleibt_auch_mit_alter_zeit(ci, tmp_path, monkeypatch):
    """Die Zeit allein genügt nicht: Stellt etwas sie zurück, schützt die Sperre bis zum Ende des Laufs."""
    venv, nehmen = _fertige_venv(ci, tmp_path, monkeypatch, 10 * TAG)
    nehmen()
    _alt(venv, 10 * TAG)
    assert ci.cmd_aufraeumen([]) == 0 and venv.exists()
    os.close(ci._CACHES_IN_NUTZUNG.pop())                # Lauf zu Ende
    assert ci.cmd_aufraeumen([]) == 0 and not venv.exists()


def test_sperre_haelt_ueber_exec(ci, tmp_path):
    """45168: Ohne Aufteilung ersetzt sich der Prozess durch den Testbefehl (auch --kurz und --detach). Dabei gingen die
    Sperren verloren. Echter Prozess, echter exec; der Befehl fragt die Sperre wie der Aufräumer ab."""
    venv = tmp_path / "py3.11-abc"
    venv.mkdir()
    frage = ("import fcntl,os,sys\nfd=os.open(sys.argv[1],os.O_RDONLY)\n"
             "try:\n    fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB); print('frei')\nexcept BlockingIOError:\n    print('belegt')\n")
    start = tmp_path / "start.py"
    start.write_text(f"""
import importlib.machinery, importlib.util, os, pathlib, sys
lader = importlib.machinery.SourceFileLoader("sci", {str(HIER / 'studio-ci')!r})
m = importlib.util.module_from_spec(importlib.util.spec_from_loader("sci", lader)); lader.exec_module(m)
m.CI = pathlib.Path({str(tmp_path)!r})
def vorbereiten(*a):
    m._cache_nehmen(pathlib.Path({str(venv)!r}))
    return dict(os.environ)
m.vorbereiten = vorbereiten
m.gruppe_rechnen("lauf", {str(tmp_path)!r}, {str(tmp_path)!r}, "none", "1", sys.executable, "-c", {frage!r}, {str(venv)!r})
""")
    r = subprocess.run([sys.executable, str(start)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and r.stdout.strip() == "belegt", r.stdout + r.stderr
    r = subprocess.run([sys.executable, "-c", frage, str(venv)], capture_output=True, text=True, timeout=30)
    assert r.stdout.strip() == "frei"                    # nach dem Ende des Laufs


def test_umgebung_im_bau_bleibt(ci):
    d = ci.CACHE / "venv" / "py3.11-abc"
    d.mkdir(parents=True)
    _alt(d, 10 * TAG)
    with ci.Lock(ci.CACHE / "venv" / "py3.11-abc.lock"):
        assert ci.cmd_aufraeumen([]) == 0 and d.exists()
    assert ci.cmd_aufraeumen([]) == 0 and not d.exists()


def test_node_modules_nutzung_setzt_zeit_und_sperre(ci, tmp_path, monkeypatch):
    arbeit = tmp_path / "arbeit"
    arbeit.mkdir()
    for f in ("package.json", "package-lock.json"):
        (arbeit / f).write_text("{}")
    monkeypatch.setattr(ci.subprocess, "run", lambda *a, **k: ci.subprocess.CompletedProcess(a, 0))
    with open(os.devnull, "w") as out:
        ci.prepare_node(arbeit, out)
        cached = next(p for p in (ci.CACHE / "node").iterdir() if p.is_dir())
        _alt(cached, 10 * TAG)
        ci.prepare_node(arbeit, out)
    assert time.time() - cached.stat().st_mtime < 60
    _alt(cached, 10 * TAG)
    assert ci.cmd_aufraeumen([]) == 0 and cached.exists()


def test_aufraeumen_wartet_auf_den_takt(ci, monkeypatch, capsys):
    alt = ci.CACHE / "venv" / "h2"
    alt.mkdir(parents=True)
    _alt(alt, 8 * TAG)
    uhr = {"t": 0.0}
    monkeypatch.setattr(ci.time, "monotonic", lambda: uhr["t"])
    monkeypatch.setattr(ci.time, "sleep", lambda s: uhr.__setitem__("t", uhr["t"] + s))
    monkeypatch.setattr(ci, "takt_laeuft", lambda: True)
    assert ci.cmd_aufraeumen([]) == 0                    # rechnet nach einer Stunde noch: nichts angefasst
    assert alt.exists() and uhr["t"] >= 3600 and "Takt-Suite rechnet noch" in capsys.readouterr().out
    monkeypatch.setattr(ci, "takt_laeuft", lambda: uhr["t"] < 3700)
    assert ci.cmd_aufraeumen([]) == 0 and not alt.exists()


@pytest.mark.parametrize("takt_ende, dauer, frei", [(3601.0, 1.8, False), (3600.0, 0.0, False), (3599.0, 1.8, False),
                                                    (3500.0, 1.8, True), (0.0, 0.0, True)])
def test_frist_beim_warten_auf_den_takt_gilt_streng(ci, monkeypatch, takt_ende, dauer, frei):
    """45168: Endete der Takt nach 3601 s, gab die letzte Abfrage nach 3601,8 s das Aufräumen noch frei."""
    uhr = {"t": 0.0}
    monkeypatch.setattr(ci.time, "monotonic", lambda: uhr["t"])
    monkeypatch.setattr(ci.time, "sleep", lambda s: uhr.__setitem__("t", uhr["t"] + s))

    def laeuft():
        uhr["t"] += dauer
        return uhr["t"] < takt_ende
    monkeypatch.setattr(ci, "takt_laeuft", laeuft)
    assert ci._takt_abwarten() is frei and uhr["t"] <= 3600 + dauer


# ---- ReviewCodex zu #37 @ 28384d34: M1 Sperre, M2 keine Linkfolge, M3 continue


def test_gehaltene_sperre_schuetzt(ci):
    """Ein Sync oder Lauf hält die Marke geteilt; der Aufräumer überspringt den Bereich, danach nicht mehr."""
    d = _bereich(ci, "agent-belegt", 5 * TAG, marke_s=5 * TAG)
    fd = ci._marke("agent-belegt", fcntl.LOCK_SH)
    try:
        assert ci.cmd_aufraeumen([]) == 0
        assert d.exists()
    finally:
        os.close(fd)
    assert ci.cmd_aufraeumen([]) == 0
    assert not d.exists() and not (_marken(ci) / "agent-belegt").exists()


def test_loeschen_unter_exklusiver_sperre(ci, monkeypatch):
    """Während rmtree kann kein Sync die Marke nehmen: Er wartet, bis der Aufräumer fertig ist."""
    d = _bereich(ci, "agent-weg", 5 * TAG)
    gesehen = []
    echt = shutil.rmtree

    def pruefen(pfad, *a, **k):
        gesehen.append(ci._marke(Path(pfad).name, fcntl.LOCK_SH, warten=False))
        return echt(pfad, *a, **k)
    monkeypatch.setattr(ci.shutil, "rmtree", pruefen)
    assert ci.cmd_aufraeumen([]) == 0
    assert gesehen == [None] and not d.exists()


def test_nutzung_kurz_vor_der_sperre(ci, monkeypatch):
    """Kommt ein Sync nach der ersten Messung und vor der Sperre, misst der Aufräumer unter der Sperre neu."""
    d = _bereich(ci, "agent-spaet", 5 * TAG, marke_s=5 * TAG)
    echt = ci._marke

    def spaet(name, art, warten=True):
        if art == fcntl.LOCK_EX:
            os.close(ci.genutzt(name))
        return echt(name, art, warten)
    monkeypatch.setattr(ci, "_marke", spaet)
    assert ci.cmd_aufraeumen([]) == 0
    assert d.exists()


def test_lauf_haelt_sperre(ci):
    """cmd_run nimmt die Marke geteilt; solange der Prozess lebt, bleibt der Bereich."""
    d = _bereich(ci, "agent-laeuft", 5 * TAG)
    (d / "tests").mkdir()
    gefangen = {}
    echt = ci.genutzt

    def merken(name):
        gefangen["fd"] = echt(name)
        return gefangen["fd"]
    ci.genutzt = merken
    try:
        with pytest.raises(SystemExit):
            ci.cmd_run(["agent-laeuft", "fehlt", "none", "60", "10", "0", "--", "true"], False)
        _alt(_marken(ci) / "agent-laeuft", 5 * TAG)
        _alt(d, 5 * TAG)
        assert ci.cmd_aufraeumen([]) == 0 and d.exists()
    finally:
        os.close(gefangen["fd"])
        ci.genutzt = echt


def test_marke_als_link_folgt_nicht(ci, tmp_path):
    fremd = tmp_path / "fremd.txt"
    fremd.write_text("x")
    _alt(fremd, 10 * TAG)
    vorher = fremd.stat().st_mtime
    d = _bereich(ci, "agent-link", 5 * TAG)
    (_marken(ci) / "agent-link").symlink_to(fremd)
    with pytest.raises(SystemExit):
        ci.genutzt("agent-link")
    assert ci.cmd_aufraeumen([]) == 1             # Marke ist ein Link: gemeldet, nichts gelöscht
    assert fremd.read_text() == "x" and fremd.stat().st_mtime == vorher and d.exists()


def test_markenordner_als_link(ci, tmp_path):
    fremd = tmp_path / "fremd"
    fremd.mkdir()
    (fremd / "wichtig").write_text("x")
    shutil.rmtree(_marken(ci))
    _marken(ci).symlink_to(fremd)
    with pytest.raises(SystemExit):
        ci.cmd_aufraeumen([])
    assert (fremd / "wichtig").read_text() == "x"


def test_frisch_nach_sortierung_haelt_rest_nicht_auf(ci, monkeypatch):
    monkeypatch.setattr(ci, "_ws_grenze", lambda: 0.0015, raising=False)
    a = _bereich(ci, "a-alt", 2 * TAG, mb=1, marke_s=2 * TAG)
    b = _bereich(ci, "b-mittel", 1 * TAG, mb=1, marke_s=1 * TAG)
    c = _bereich(ci, "c-jung", 3 * 3600, mb=1, marke_s=3 * 3600)
    echt = sorted

    def sortieren(werte, **k):
        aus = echt(werte, **k)
        if k.get("key") is not None:
            os.close(ci.genutzt("a-alt"))        # a wird nach dem Sortieren genutzt
        return aus
    monkeypatch.setattr(ci, "sorted", sortieren, raising=False)
    assert ci.cmd_aufraeumen([]) == 0
    assert a.exists() and not b.exists() and not c.exists()


# ---- ReviewCodex zu #37 @ 7b0b35e4: Hardlink, FIFO, Reihenfolge in ensure_dirs, Putzen ohne Sperre


def test_marke_als_hardlink_schreibt_nicht_fremd(ci, tmp_path):
    fremd = tmp_path / "fremd.txt"
    fremd.write_text("abc")
    os.link(fremd, _marken(ci) / "agent-hart")
    _bereich(ci, "agent-hart", 0)
    with pytest.raises(SystemExit):
        ci.genutzt("agent-hart")
    assert fremd.read_text() == "abc"


def test_fifo_als_marke_haengt_nicht(ci):
    import signal

    def abbruch(*_a):
        raise TimeoutError("Aufräumen hängt")
    alt = signal.signal(signal.SIGALRM, abbruch)
    os.mkfifo(_marken(ci) / "weg")
    signal.alarm(5)
    try:
        assert ci.cmd_aufraeumen([]) == 1        # gemeldet, nicht still entfernt
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, alt)
    assert (_marken(ci) / "weg").exists()


def test_ci_als_link_legt_im_ziel_nichts_an(ci, tmp_path):
    fremd = tmp_path / "fremd"
    fremd.mkdir()
    shutil.rmtree(ci.CI)
    ci.CI.symlink_to(fremd)
    with pytest.raises(SystemExit):
        ci.ensure_dirs()
    assert list(fremd.iterdir()) == []


def test_putzen_loescht_nie_ohne_sperre(ci, monkeypatch):
    (_marken(ci) / "weg").write_bytes(b"1")

    def eio(*_a, **_k):
        raise OSError(5, "Ein-/Ausgabefehler")
    monkeypatch.setattr(ci, "_marke", eio)
    assert ci.cmd_aufraeumen([]) == 1
    assert (_marken(ci) / "weg").exists()


# ---- ReviewCodex zu #37 @ b0383dd6: Marke zwischen open und fstat entfernt


@pytest.mark.parametrize("vorher", [True, False])
def test_marke_eben_entfernt_wird_neu_geoeffnet(ci, monkeypatch, vorher):
    """Ein Aufräumer entfernt die Marke zwischen open und dem ersten fstat (st_nlink 0): neu öffnen, nicht ablehnen.
    vorher=False: erster Sync, die Marke entsteht eben erst und wird sofort geputzt."""
    if vorher:
        (_marken(ci) / "agent-wechsel").write_bytes(b"1")
    echt = os.open
    schon = []

    def oeffnen(pfad, *a, **k):
        fd = echt(pfad, *a, **k)
        if pfad == "agent-wechsel" and not schon:
            schon.append(1)
            os.unlink(pfad, dir_fd=k["dir_fd"])     # der Aufräumer war schneller
        return fd
    with monkeypatch.context() as m:              # nur os.open ersetzen; die Pfade der Fixture bleiben
        m.setattr(ci.os, "open", oeffnen)
        fd = ci.genutzt("agent-wechsel")
    try:
        st = os.fstat(fd)
        assert st.st_nlink == 1 and (_marken(ci) / "agent-wechsel").stat().st_ino == st.st_ino
        assert (_marken(ci) / "agent-wechsel").read_bytes() == b"1"
    finally:
        os.close(fd)
