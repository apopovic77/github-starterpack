"""#5310 (Cloud 20118 zu cloud-api #5282): Die Test-venv von studio-ci installiert mit den Fassungen des Repos.

Liegt `constraints.txt` im Testordner neben den requirements, geht sie bei jeder Installation als `-c` an pip,
auch ohne Paketstände aus Produktion (Läufe von mac) und im Rückfall „ohne Vorgabe“. Ihr Inhalt gehört zum
Cache-Schlüssel. Repos ohne die Datei behalten ihren Schlüssel.

pip und venv sind Attrappen: Geprüft wird, was studio-ci aufruft, nicht pip selbst.
"""
import importlib.machinery
import importlib.util
import io
from pathlib import Path
from types import SimpleNamespace

import pytest

HIER = Path(__file__).resolve().parent.parent


def _lade(name, datei):
    lo = importlib.machinery.SourceFileLoader(name, str(HIER / datei))
    sp = importlib.util.spec_from_loader(name, lo)
    m = importlib.util.module_from_spec(sp)
    lo.exec_module(m)
    return m


ci = _lade("studio_ci_5310", "studio-ci")

FASSUNGEN = "fastapi==0.136.1\nstarlette==1.0.0\npydantic==2.13.3\n"


class PipAttrappe:
    """Merkt sich jeden Aufruf. `scheitern(aufruf)` entscheidet, ob ein `pip install -r …` scheitert."""

    def __init__(self, scheitern=lambda aufruf: False):
        self.aufrufe = []
        self.scheitern = scheitern

    def __call__(self, cmd, **kw):
        cmd = [str(x) for x in cmd]
        self.aufrufe.append(cmd)
        if cmd[1:3] == ["-m", "venv"]:
            Path(cmd[3], "bin").mkdir(parents=True, exist_ok=True)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[1:2] == ["-c"]:  # Python-Version
            return SimpleNamespace(returncode=0, stdout="3.11\n", stderr="")
        rc = 1 if ("-r" in cmd and self.scheitern(cmd)) else 0
        return SimpleNamespace(returncode=rc, stdout="", stderr="")

    def installationen(self):
        return [a for a in self.aufrufe if "-r" in a]


def _c_dateien(aufruf):
    return [Path(aufruf[i + 1]) for i, x in enumerate(aufruf) if x == "-c"]


@pytest.fixture
def umgebung(monkeypatch, tmp_path):
    cache = tmp_path / "cache"
    (cache / "venv").mkdir(parents=True)
    monkeypatch.setattr(ci, "CACHE", cache)
    monkeypatch.setattr(ci, "pick_python", lambda want, out: "/attrappe/python3")
    return tmp_path


def _arbeitsbereich(basis: Path, name: str, fassungen=None, prod=None) -> Path:
    root = basis / name
    wd = root / "backend"
    wd.mkdir(parents=True)
    (wd / "requirements.txt").write_text("fastapi>=0.115.0\npytest\n")
    if fassungen is not None:
        (wd / "constraints.txt").write_text(fassungen)
    if prod is not None:
        (root / ".studio-test").mkdir()
        (root / ".studio-test" / "python").write_text("3.11\n")
        (root / ".studio-test" / "constraints.txt").write_text(prod)
    return root


def _bauen(monkeypatch, root: Path, pip: PipAttrappe):
    monkeypatch.setattr(ci.subprocess, "run", pip)
    out = io.StringIO()
    env = ci.prepare_python(root / "backend", ["requirements.lock", "requirements.txt", "requirements-dev.txt",
                                               "requirements-test.txt"], out, (), root=root)
    return Path(env["VIRTUAL_ENV"]), out.getvalue()


def test_ohne_produktion_installiert_mit_den_fassungen_des_repos(umgebung, monkeypatch):
    """Lauf von mac: keine Paketstände aus Produktion, nur die constraints.txt des Repos."""
    pip = PipAttrappe()
    venv, log = _bauen(monkeypatch, _arbeitsbereich(umgebung, "ws1", FASSUNGEN), pip)
    inst = pip.installationen()
    assert inst, "keine Installation"
    for aufruf in inst:
        dateien = _c_dateien(aufruf)
        assert len(dateien) == 1, aufruf
        assert dateien[0].read_text() == FASSUNGEN
    # auch pytest/pytest-xdist laufen mit der Vorgabe
    assert any("pytest-xdist" in a and _c_dateien(a) for a in pip.aufrufe)
    assert "constraints.txt des Repos: 3 Zeilen" in log
    assert not (venv / ".ohne-abgleich").exists()


def test_mit_produktion_gelten_beide_vorgaben(umgebung, monkeypatch):
    pip = PipAttrappe()
    _bauen(monkeypatch, _arbeitsbereich(umgebung, "ws1", FASSUNGEN, prod="fastapi==0.136.1\nanyio==4.9.0\n"), pip)
    for aufruf in pip.installationen():
        inhalte = sorted(p.read_text() for p in _c_dateien(aufruf))
        assert inhalte == sorted([FASSUNGEN, "anyio==4.9.0\nfastapi==0.136.1\n"]), aufruf


def test_rueckfall_ohne_produktion_behaelt_die_fassungen_des_repos(umgebung, monkeypatch):
    """Passen die Stände aus Produktion nicht, baut studio-ci ohne sie, aber nie ohne die des Repos."""
    pip = PipAttrappe(scheitern=lambda a: len(_c_dateien(a)) == 2)
    venv, log = _bauen(monkeypatch, _arbeitsbereich(umgebung, "ws1", FASSUNGEN, prod="fastapi==0.99.0\n"), pip)
    letzte = pip.installationen()[-1]
    assert [p.read_text() for p in _c_dateien(letzte)] == [FASSUNGEN]
    assert (venv / ".ohne-abgleich").exists()
    assert "Fassungen des Repos gelten weiter" in log


def test_streng_bricht_bei_widerspruch_weiter_ab(umgebung, monkeypatch):
    root = _arbeitsbereich(umgebung, "ws1", FASSUNGEN, prod="fastapi==0.99.0\n")
    (root / ".studio-test" / "streng").write_text("1")
    pip = PipAttrappe(scheitern=lambda a: len(_c_dateien(a)) == 2)
    with pytest.raises(SystemExit) as e:
        _bauen(monkeypatch, root, pip)
    assert e.value.code == 3


def test_fassungen_gehoeren_zum_cache_schluessel(umgebung, monkeypatch):
    a, _ = _bauen(monkeypatch, _arbeitsbereich(umgebung, "ws1", FASSUNGEN), PipAttrappe())
    b, _ = _bauen(monkeypatch, _arbeitsbereich(umgebung, "ws2", FASSUNGEN.replace("2.13.3", "2.13.2")),
                  PipAttrappe())
    c, _ = _bauen(monkeypatch, _arbeitsbereich(umgebung, "ws3", None), PipAttrappe())
    assert len({a.name, b.name, c.name}) == 3


def test_ohne_datei_bleibt_alles_wie_bisher(umgebung, monkeypatch):
    """Repos ohne constraints.txt: keine Vorgabe, derselbe Schlüssel wie vor #5310 (kein Neubau aller Caches)."""
    pip = PipAttrappe()
    venv, log = _bauen(monkeypatch, _arbeitsbereich(umgebung, "ws1", None), pip)
    assert all(not _c_dateien(a) for a in pip.installationen())
    assert "constraints.txt des Repos" not in log
    wd = umgebung / "ws1" / "backend"
    alt = "py3.11-" + ci.hashlib.sha256((ci.sha_files(wd, ["requirements.txt"]) + "|" + "" + "|" + "")
                                        .encode()).hexdigest()[:16]
    assert venv.name == alt
