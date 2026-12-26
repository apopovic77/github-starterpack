"""#7423: Browser für Playwright auf studio, nur wenn das Repo sie verlangt (`TEST_BROWSER` in .devops/studio-test.conf).

Anlass: kundenrundgang `tests/test_browser.py` startete auf studio keinen Browser (43 rot, „Executable doesn't exist“).
Auf studio gab es keinen Playwright-Cache, und HOME ist je Lauf leer. Geprüft wird `vorbereiten` am echten Skript; nur
die venv, node_modules, der Git-Index und die Aufrufe von `playwright install` sind nachgebaut. Kein Netz.

#8440: Auch Node-Repos bekommen den Browser, und mit der headless-shell steht ihr Pfad in CHROME_BIN. Das installierte
Google Chrome stürzt auf studio bei jedem Schließen ab."""
import importlib.machinery
import importlib.util
import io
import subprocess
from pathlib import Path

import pytest

HIER = Path(__file__).resolve().parent.parent


def _laden():
    lader = importlib.machinery.SourceFileLoader("studio_ci_browser", str(HIER / "studio-ci"))
    spec = importlib.util.spec_from_loader("studio_ci_browser", lader)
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
    m.ensure_dirs()
    venv = home / "ci" / "cache" / "venv" / "py3.13-test"
    aufrufe = {"python": 0, "install": []}

    def python(workdir, req, out, extra, root=None):
        aufrufe["python"] += 1
        return {"VIRTUAL_ENV": str(venv), "PATH": f"{venv}/bin:" + m.BREW_PATH}

    monkeypatch.setattr(m, "prepare_python", python)
    monkeypatch.setattr(m, "build_git_index", lambda *a, **k: None)
    monkeypatch.setattr(m, "raise_nofile", lambda *a, **k: None)
    monkeypatch.setattr(m, "_pg_aktiv", lambda: False, raising=False)
    m.aufrufe, m.venv = aufrufe, venv
    return m


def _repo(tmp_path, zeilen):
    root = tmp_path / "ws"
    (root / ".devops").mkdir(parents=True)
    (root / ".devops" / "studio-test.conf").write_text("TEST_SETUP=python\n" + zeilen)
    return root


class _Installation:
    """Nachgebautes `playwright install`: zeichnet Aufruf, Umgebung und eigene Prozessgruppe auf."""
    pid = 4242

    def __init__(self, ci, argv, rc, frist, **k):
        self.argv, self.rc, self.frist, self.k = list(argv), rc, frist, k
        self.returncode = None
        ci.aufrufe["install"].append((self.argv, dict(k.get("env") or {})))
        ci.aufrufe["gruppe"].append(k.get("start_new_session"))

    def communicate(self, timeout=None):
        if self.frist:
            raise subprocess.TimeoutExpired(self.argv, timeout)
        self.returncode = self.rc
        return ("Fehler: Download abgebrochen\n" if self.rc else ""), None

    def wait(self, timeout=None):
        self.returncode = -15
        return self.returncode


def _programm(pfad):
    pfad.parent.mkdir(parents=True, exist_ok=True)
    pfad.write_text("")
    pfad.chmod(0o755)


def _install(ci, monkeypatch, rc=0, frist=False, programm=_programm, trocken_rc=0):
    echt = subprocess.Popen
    ci.aufrufe.setdefault("gruppe", [])
    ci.aufrufe.setdefault("killpg", [])

    def popen(argv, *a, **k):
        if "install" in argv and any("playwright" in str(x) for x in argv):
            return _Installation(ci, argv, rc, frist, **k)
        return echt(argv, *a, **k)

    def run(argv, *a, **k):
        """`playwright install --dry-run chromium-headless-shell`, Ausgabe wie Playwright 1.60."""
        assert list(argv[-3:]) == ["install", "--dry-run", "chromium-headless-shell"], argv
        ci.aufrufe.setdefault("trocken", []).append(list(argv))
        ordner = Path(k["env"]["PLAYWRIGHT_BROWSERS_PATH"]) / "chromium_headless_shell-1223"
        programm(ordner / "chrome-headless-shell-mac-arm64" / "chrome-headless-shell")
        aus = f"Chrome Headless Shell 148.0 (playwright chromium-headless-shell v1223)\n  Install location:    {ordner}\n"
        if trocken_rc == "frist":
            raise subprocess.TimeoutExpired(argv, k["timeout"])
        return subprocess.CompletedProcess(argv, trocken_rc, stdout=aus)

    monkeypatch.setattr(ci.subprocess, "run", run)
    monkeypatch.setattr(ci.subprocess, "Popen", popen)
    monkeypatch.setattr(ci.os, "killpg", lambda pid, sig: ci.aufrufe["killpg"].append((pid, sig)))


def _vorbereiten(ci, tmp_path, root, setup="python"):
    out = io.StringIO()
    env = ci.vorbereiten(root, root, setup, tmp_path / "lauf", out)
    return env, out.getvalue()


def test_ohne_schluessel_kein_browser(ci, tmp_path, monkeypatch):
    _install(ci, monkeypatch)
    env, _ = _vorbereiten(ci, tmp_path, _repo(tmp_path, "TEST_CMD=python -m pytest -q\n"))
    assert ci.aufrufe["install"] == [] and "PLAYWRIGHT_BROWSERS_PATH" not in env and ci.aufrufe["python"] == 1


def test_gueltiger_schluessel_installiert_in_den_cache_des_benutzers(ci, tmp_path, monkeypatch):
    _install(ci, monkeypatch)
    env, aus = _vorbereiten(ci, tmp_path, _repo(tmp_path, "TEST_BROWSER=chromium-headless-shell\n"))
    cache = str(ci.CACHE / "ms-playwright")
    assert [a for a, _ in ci.aufrufe["install"]] == [
        [str(ci.venv / "bin" / "python"), "-m", "playwright", "install", "chromium-headless-shell"]]
    _, umgebung = ci.aufrufe["install"][0]
    assert umgebung["PLAYWRIGHT_BROWSERS_PATH"] == cache and umgebung["HOME"] == str(ci.HOME)
    # Der Lauf selbst bekommt den Cache, sein HOME bleibt das leere je Lauf.
    assert env["PLAYWRIGHT_BROWSERS_PATH"] == cache and env["HOME"] == str(tmp_path / "lauf" / "home")
    assert "Browser für Playwright bereit" in aus
    assert env["CHROME_BIN"] == f"{cache}/chromium_headless_shell-1223/chrome-headless-shell-mac-arm64/chrome-headless-shell"


def test_mehrere_namen_einmal_und_sortiert(ci, tmp_path, monkeypatch):
    _install(ci, monkeypatch)
    _vorbereiten(ci, tmp_path, _repo(tmp_path, "TEST_BROWSER=webkit chromium webkit\n"))
    assert [a[4:] for a, _ in ci.aufrufe["install"]] == [["chromium", "webkit"]]


@pytest.mark.parametrize("wert", ["chrome", "chromium;rm", "--with-deps", "chromium --force"])
def test_ungueltiger_schluessel_rc_2_vor_der_venv(ci, tmp_path, monkeypatch, wert):
    _install(ci, monkeypatch)
    out = io.StringIO()
    with pytest.raises(SystemExit) as e:
        ci.vorbereiten(*(lambda r: (r, r))(_repo(tmp_path, f"TEST_BROWSER={wert}\n")), "python", tmp_path / "lauf", out)
    assert e.value.code == 2 and "TEST_BROWSER: ungültige Angabe" in out.getvalue()
    assert ci.aufrufe["python"] == 0 and ci.aufrufe["install"] == []


@pytest.mark.parametrize("frist", [False, True])
def test_gescheiterte_installation_beendet_den_lauf(ci, tmp_path, monkeypatch, frist):
    _install(ci, monkeypatch, rc=1, frist=frist)
    out = io.StringIO()
    with pytest.raises(SystemExit) as e:
        ci.vorbereiten(*(lambda r: (r, r))(_repo(tmp_path, "TEST_BROWSER=chromium\n")), "python", tmp_path / "lauf", out)
    assert e.value.code == 1 and "Browser für Playwright nicht installiert" in out.getvalue()
    assert ci.aufrufe["gruppe"] == [True]
    # Nach der Frist geht die ganze Prozessgruppe (Node-Treiber von Playwright), nicht nur der Python-Prozess.
    assert ci.aufrufe["killpg"] == ([(_Installation.pid, ci.signal.SIGTERM)] if frist else [])


def _node(ci, monkeypatch, mit_playwright=True):
    """Nachgebautes `prepare_node`: Marke im Arbeitsbereich, das Paket im Cache wie nach `npm ci`."""
    def node(workdir, out):
        (workdir / "node_modules").mkdir(exist_ok=True)
        (workdir / "node_modules" / ".studio-ci-key").write_text("abc123")
        if mit_playwright:
            paket = ci.CACHE / "node" / "abc123" / "node_modules" / "playwright"
            paket.mkdir(parents=True, exist_ok=True)
            (paket / "cli.js").write_text("")
        return {"PATH": f"{workdir}/node_modules/.bin:" + ci.BREW_PATH}

    monkeypatch.setattr(ci, "prepare_node", node)


def test_node_bekommt_browser_und_chrome_bin(ci, tmp_path, monkeypatch):
    _install(ci, monkeypatch)
    _node(ci, monkeypatch)
    root = _repo(tmp_path, "TEST_BROWSER=chromium-headless-shell\n")
    env, _ = _vorbereiten(ci, tmp_path, root, setup="node")
    cache = ci.CACHE / "ms-playwright"
    # Aus dem Cache, nicht aus dem Arbeitsbereich: Verschwindet der, räumt Playwright sonst den Browser weg.
    assert [a for a, _ in ci.aufrufe["install"]] == [
        ["node", str(ci.CACHE / "node" / "abc123" / "node_modules" / "playwright" / "cli.js"), "install", "chromium-headless-shell"]]
    assert env["PLAYWRIGHT_BROWSERS_PATH"] == str(cache) and Path(env["CHROME_BIN"]).is_file()
    assert Path(env["CHROME_BIN"]).name == "chrome-headless-shell" and str(env["CHROME_BIN"]).startswith(str(cache))
    assert env["PATH"].startswith(f"{root}/node_modules/.bin:") and env["HOME"] == str(tmp_path / "lauf" / "home")


def test_node_ohne_schluessel_unveraendert(ci, tmp_path, monkeypatch):
    _install(ci, monkeypatch)
    _node(ci, monkeypatch)
    env, _ = _vorbereiten(ci, tmp_path, _repo(tmp_path, ""), setup="node")
    assert ci.aufrufe["install"] == [] and "CHROME_BIN" not in env and "PLAYWRIGHT_BROWSERS_PATH" not in env


def test_node_ohne_playwright_rc_2(ci, tmp_path, monkeypatch):
    _install(ci, monkeypatch)
    _node(ci, monkeypatch, mit_playwright=False)
    out = io.StringIO()
    root = _repo(tmp_path, "TEST_BROWSER=chromium-headless-shell\n")
    with pytest.raises(SystemExit) as e:
        ci.vorbereiten(root, root, "node", tmp_path / "lauf", out)
    assert e.value.code == 2 and "playwright steht nicht in package.json" in out.getvalue()


def test_anderer_browser_setzt_chrome_bin_nicht(ci, tmp_path, monkeypatch):
    _install(ci, monkeypatch)
    env, _ = _vorbereiten(ci, tmp_path, _repo(tmp_path, "TEST_BROWSER=webkit\n"))
    assert "CHROME_BIN" not in env and "trocken" not in ci.aufrufe


def _ohne_recht(pfad):
    _programm(pfad)
    pfad.chmod(0o644)


@pytest.mark.parametrize("fall", [
    dict(programm=lambda p: None), dict(programm=lambda p: p.mkdir(parents=True)), dict(programm=_ohne_recht),
    dict(trocken_rc=1), dict(trocken_rc="frist"),
], ids=["fehlt", "ordner", "nicht ausfuehrbar", "fehler mit Teilausgabe", "frist"])
def test_ohne_sicheres_programm_rc_1(ci, tmp_path, monkeypatch, fall):
    """Cloud-worker2 zu PR #62: Nur eine ausführbare Datei aus einer erfolgreichen Auskunft wird CHROME_BIN."""
    _install(ci, monkeypatch, **fall)
    out = io.StringIO()
    root = _repo(tmp_path, "TEST_BROWSER=chromium-headless-shell\n")
    with pytest.raises(SystemExit) as e:
        ci.vorbereiten(root, root, "python", tmp_path / "lauf", out)
    assert e.value.code == 1 and "Programm von chromium-headless-shell nicht gefunden" in out.getvalue()
