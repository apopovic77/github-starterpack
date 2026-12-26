"""#7325: TEST_ENV aus .devops/studio-test.conf gilt für jeden Lauf, auch mit --cmd.

Anlass 17.12.: `studio-test --local --cmd …` ersetzte den TEST_CMD der cloud-api samt CLOUD_API_DATA_DIR. Die Tests
liefen am Kern als alex gegen die echte /var/lib/cloud-api, die laufende cloud-api verlor ihr Registry-WAL.
Eine Warnung hätte niemand gelesen, deshalb setzt studio-test die Umgebung selbst, auf jedem Rechenort.
"""
import importlib.machinery
import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

HIER = Path(__file__).resolve().parent.parent


def _laden(name):
    l = importlib.machinery.SourceFileLoader(name, str(HIER / "studio-test"))
    s = importlib.util.spec_from_loader(name, l)
    m = importlib.util.module_from_spec(s)
    l.exec_module(m)
    return m


st = _laden("studio_test_env_7325")

# Merkt sich, was der Befehl sieht: Datenordner, ob er existiert, und die Argumente.
SKRIPT = 'printf "%s|%s|%s" "${CLOUD_API_DATA_DIR:-LEER}" "$(test -d "${CLOUD_API_DATA_DIR:-/nix}" && echo da)" "$*" > "$MERK"'


def _repo(tmp_path, conf_text):
    root = tmp_path / "repo"
    (root / ".devops").mkdir(parents=True)
    (root / ".devops" / "studio-test.conf").write_text(conf_text)
    return root


@pytest.fixture
def linux(tmp_path, monkeypatch):
    monkeypatch.setattr(st.sys, "platform", "linux")
    monkeypatch.delenv("TMPDIR", raising=False)
    monkeypatch.delenv("CLOUD_API_DATA_DIR", raising=False)
    monkeypatch.setattr(st, "PLATZ_DIR", tmp_path / "plaetze")  # #6589: nicht die echten Plätze am Kern belegen
    merk = tmp_path / "merk.txt"
    monkeypatch.setenv("MERK", str(merk))
    return merk


def test_cmd_bekommt_test_env_und_ordner(linux, tmp_path):
    """Der Kern des Vorfalls: eigener Befehl (--cmd), trotzdem eigener Datenordner unter dem TMPDIR des Laufs."""
    root = _repo(tmp_path, "TEST_SETUP=none\nTEST_CMD=false\nTEST_ENV=CLOUD_API_DATA_DIR=$TMPDIR/daten\n")
    conf = st.load_conf(root, {"TEST_CMD": f"sh -c '{SKRIPT}' x"})
    assert st.run_local(root, conf, ["a", "b"], 60) == 0
    daten, da, args = linux.read_text().split("|")
    assert Path(daten).name == "daten" and Path(daten).parent.name.startswith("studio-test-lokal-")
    assert da == "da"  # Name auf _DIR: angelegt, bevor der Befehl startet
    assert args == "a b"  # Testargumente kommen weiter an
    assert not Path(daten).exists()  # mit dem TMPDIR des Laufs wieder weg


def test_ohne_test_env_bleibt_der_befehl_unveraendert(tmp_path):
    root = _repo(tmp_path, "TEST_SETUP=none\nTEST_CMD=python -m pytest -q\n")
    assert st.load_conf(root)["cmd"] == ["python", "-m", "pytest", "-q"]
    assert st.load_conf(root, {"TEST_CMD": "echo hallo"})["cmd"] == ["echo", "hallo"]


def test_test_env_gilt_auch_fuer_den_befehl_aus_der_conf(tmp_path):
    root = _repo(tmp_path, "TEST_SETUP=none\nTEST_CMD=echo eins\nTEST_ENV=A_B=1\n")
    cmd = st.load_conf(root)["cmd"]
    assert cmd[:2] == ["sh", "-c"] and cmd[-2:] == ["echo", "eins"]
    r = subprocess.run(cmd[:4] + ["sh", "-c", 'printf %s "$A_B"'], capture_output=True, text=True)
    assert r.stdout == "1"


@pytest.mark.parametrize("wert", [
    "X=$(id)", "X=`id`", "X=a;rm", "X=a b'c", 'X="a"', "kleinbuchstaben=1", "OHNEGLEICH", "X=$HOME", "X=${TMPDIR}",
])
def test_ungueltiges_test_env_bricht_ab(tmp_path, wert):
    """Nichts wird still verworfen: Ein fehlender Datenordner wäre genau der Vorfall."""
    root = _repo(tmp_path, f"TEST_SETUP=none\nTEST_CMD=true\nTEST_ENV={wert}\n")
    with pytest.raises(SystemExit) as e:
        st.load_conf(root)
    assert "TEST_ENV ungültig" in str(e.value)


def test_ohne_tmpdir_bricht_der_lauf_ab_statt_auf_wurzel_zu_zeigen(tmp_path):
    cmd = st.mit_umgebung(st.umgebung_lesen("CLOUD_API_DATA_DIR=$TMPDIR/daten"), ["true"])
    env = {k: v for k, v in os.environ.items() if k != "TMPDIR"}
    r = subprocess.run(cmd, env=env, capture_output=True, text=True)
    assert r.returncode != 0 and "TMPDIR fehlt" in r.stderr


def test_python_verweis_wenn_nur_python3_da_ist(tmp_path, monkeypatch):
    """Ohne venv gibt es am Kern nur python3; der TEST_CMD der cloud-api ruft `python`. Ohne Verweis wich man auf
    --cmd aus und verlor die Umgebung."""
    nur3 = tmp_path / "bin"
    nur3.mkdir()
    p3 = nur3 / "python3"
    p3.write_text("#!/bin/sh\necho drei\n")
    p3.chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    env = st.lokale_umgebung(tmp_path, {"setup": "python"}, {"PATH": str(nur3)})
    r = subprocess.run(["python"], env=env, capture_output=True, text=True)
    assert r.stdout.strip() == "drei"
    assert st.lokale_umgebung(tmp_path, {"setup": "none"}, {"PATH": str(nur3)})["PATH"] == str(nur3)
