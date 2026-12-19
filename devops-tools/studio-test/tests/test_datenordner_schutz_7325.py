"""#7325 (Cloud f9241c5e): Lokale Läufe am Kern sehen die echten Datenordner nicht, unabhängig von Zweig und Befehl.

Am 17.12. trafen Tests zweimal das Register der cloud-api, zuletzt ein Prüflauf mit --cmd auf einem Zweig ohne TEST_ENV.
Jetzt verdeckt studio-test jeden beschreibbaren Datenordner per Benutzer- und Einhänge-Namensraum (ohne root) und setzt
CLOUD_API_DATA_DIR auf einen leeren Ordner des Laufs. Geht das Verdecken nicht, startet der Lauf nicht.
"""
import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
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


st = _laden("studio_test_datenordner_7325")


def _ns_geht():
    if not sys.platform.startswith("linux") or not shutil.which("unshare"):
        return False
    return subprocess.run(["unshare", "--user", "--map-root-user", "--mount", "true"], capture_output=True).returncode == 0


linux_ns = pytest.mark.skipif(not _ns_geht(), reason="keine Benutzer-Namensräume (nur am Kern relevant)")


@pytest.fixture
def baum(tmp_path):
    w = tmp_path / "var-lib"
    (w / "dienst-a").mkdir(parents=True)
    (w / "dienst-a" / "register.db").write_text("echt\n")
    (w / "nur-lesen").mkdir()
    (w / "nur-lesen").chmod(0o555)
    (w / "verweis").symlink_to(w / "dienst-a")
    (w / "datei").write_text("x")
    repo_heim = w / "mit-repo"
    (repo_heim / "repo").mkdir(parents=True)
    yield w, repo_heim / "repo"
    (w / "nur-lesen").chmod(0o755)


def test_schutz_ordner_nimmt_nur_beschreibbare_verzeichnisse_ohne_verweis_und_ohne_repo(baum, tmp_path):
    w, repo = baum
    if os.getuid() == 0:
        pytest.skip("als root ist alles beschreibbar")
    extra = tmp_path / "bots"
    extra.mkdir()
    aus = st.schutz_ordner(tmp_path / "anderes-repo", wurzeln=(str(w),), extra=(str(extra),))
    assert [p.name for p in aus] == ["dienst-a", "mit-repo", "bots"]
    aus = st.schutz_ordner(repo, wurzeln=(str(w),), extra=())       # das Repo liegt in mit-repo: bleibt sichtbar
    assert [p.name for p in aus] == ["dienst-a"]


def test_ohne_ordner_bleibt_der_befehl_gleich():
    assert st.abschotten(["echo", "x"], []) == ["echo", "x"]


def test_datenordner_vorgabe(tmp_path):
    env = st.mit_datenordner({"PATH": "/bin"}, str(tmp_path))
    assert env["CLOUD_API_DATA_DIR"] == str(tmp_path / "daten") and (tmp_path / "daten").is_dir()
    assert st.mit_datenordner({"CLOUD_API_DATA_DIR": "/eigen"}, str(tmp_path))["CLOUD_API_DATA_DIR"] == "/eigen"


@linux_ns
def test_verdeckt_lesen_schreiben_aushaengen_nicht_und_kennung_bleibt(baum, tmp_path):
    w, _ = baum
    ordner = w / "dienst-a"
    skript = ('import os, subprocess; d = os.environ["D"]; print(len(os.listdir(d)));'
              'r = subprocess.run(["umount", d], capture_output=True); print(r.returncode != 0);'
              'print(len(os.listdir(d)));'
              'ok = True\ntry:\n  open(os.path.join(d, "neu"), "w")\nexcept OSError:\n  ok = False\nprint(ok); print(os.getuid())')
    r = subprocess.run(st.abschotten([sys.executable, "-c", skript], [ordner]), capture_output=True, text=True,
                       env={**os.environ, "D": str(ordner)}, timeout=60)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["0", "True", "0", "False", str(os.getuid())]
    assert (ordner / "register.db").read_text() == "echt\n" and not (ordner / "neu").exists()


@linux_ns
def test_lokaler_lauf_verdeckt_und_setzt_datenordner(baum, tmp_path, monkeypatch):
    w, _ = baum
    monkeypatch.setattr(st.sys, "platform", "linux")
    monkeypatch.setattr(st, "PLATZ_DIR", tmp_path / "plaetze")
    monkeypatch.setattr(st, "SCHUTZ_WURZELN", (str(w),))
    monkeypatch.setattr(st, "SCHUTZ_EXTRA", ())
    merk = tmp_path / "merk.txt"
    monkeypatch.setenv("MERK", str(merk))
    monkeypatch.delenv("CLOUD_API_DATA_DIR", raising=False)
    wd = tmp_path / "repo"
    wd.mkdir()
    skript = f'ls -A "{w / "dienst-a"}" | wc -l > "$MERK"; printf %s "$CLOUD_API_DATA_DIR" >> "$MERK"'
    conf = {"sub": "", "setup": "none", "cmd": ["sh", "-c", skript], "teile": 1}
    assert st.run_local(wd, conf, [], 60) == 0
    zahl, daten = merk.read_text().split("\n", 1)
    assert zahl.strip() == "0" and daten.endswith("/daten") and "studio-test-lokal-" in daten


def test_lokaler_lauf_startet_nicht_ohne_schutz(baum, tmp_path, monkeypatch):
    """Fail-closed: geht das Verdecken nicht (unshare fehlt oder ist verboten), läuft nichts."""
    w, _ = baum
    if os.getuid() == 0:
        pytest.skip("als root ist alles beschreibbar")
    monkeypatch.setattr(st.sys, "platform", "linux")
    monkeypatch.setattr(st, "PLATZ_DIR", tmp_path / "plaetze")
    monkeypatch.setattr(st, "SCHUTZ_WURZELN", (str(w),))
    monkeypatch.setattr(st, "SCHUTZ_EXTRA", ())
    attrappe = tmp_path / "bin"
    attrappe.mkdir()
    (attrappe / "unshare").write_text("#!/bin/sh\nexit 1\n")
    (attrappe / "unshare").chmod(0o755)
    monkeypatch.setenv("PATH", f"{attrappe}:{os.environ['PATH']}")
    merk = tmp_path / "gelaufen"
    wd = tmp_path / "repo"
    wd.mkdir()
    conf = {"sub": "", "setup": "none", "cmd": ["sh", "-c", f'touch "{merk}"'], "teile": 1}
    assert st.run_local(wd, conf, [], 60) == st.SCHUTZ_RC
    assert not merk.exists()


def test_venv_verweis_in_datenordner_haelt_ihn_sichtbar(baum, tmp_path):
    """Worktrees verweisen mit .venv oft auf eine venv anderswo. Liegt sie in einem Datenordner, bleibt er sichtbar,
    sonst fiele Python im Lauf auf das System zurück (ModuleNotFoundError)."""
    w, _ = baum
    if os.getuid() == 0:
        pytest.skip("als root ist alles beschreibbar")
    venv = w / "dienst-a" / "venvs" / "x"
    (venv / "bin").mkdir(parents=True)
    repo = tmp_path / "wt"
    (repo / "backend").mkdir(parents=True)
    (repo / "backend" / ".venv").symlink_to(venv, target_is_directory=True)
    namen = [p.name for p in st.schutz_ordner(repo, wurzeln=(str(w),), extra=(), arbeitsordner=repo / "backend")]
    assert "dienst-a" not in namen and "mit-repo" in namen
    namen = [p.name for p in st.schutz_ordner(repo, wurzeln=(str(w),), extra=())]   # ohne Arbeitsordner: verdeckt
    assert "dienst-a" in namen


@linux_ns
def test_hinweis_ohne_venv(baum, tmp_path, monkeypatch, capsys):
    w, _ = baum
    monkeypatch.setattr(st.sys, "platform", "linux")
    monkeypatch.setattr(st, "PLATZ_DIR", tmp_path / "plaetze")
    monkeypatch.setattr(st, "SCHUTZ_WURZELN", (str(w),))
    monkeypatch.setattr(st, "SCHUTZ_EXTRA", ())
    wd = tmp_path / "repo"
    wd.mkdir()
    conf = {"sub": "", "setup": "python", "cmd": ["true"], "teile": 1}
    assert st.run_local(wd, conf, [], 60) == 0
    assert "kein venv im Repo" in capsys.readouterr().err
