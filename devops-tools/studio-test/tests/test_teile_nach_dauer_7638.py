"""#7638: Testdateien nach gemessener Dauer auf die Teile verteilen."""
from __future__ import annotations

import io
import json
import os
import sys

import pytest

from test_studio_ci_vorrang_6518 import ci  # noqa: F401

RUN = "20261219-100000-abcdef"


def dateien(n, ab=0):
    return [f"tests/test_{i:03d}.py" for i in range(ab, ab + n)]


def summen(parts, dauer, mittel=0.0):
    return [sum(dauer.get(f, mittel) for f in p) for p in parts]


def test_der_befund_vom_19_dezember(ci):
    """Reihum trifft jede sechste Datei denselben Teil. Sind genau die langsam, rechnet er allein weiter."""
    files = dateien(390)
    dauer = {f: (30.0 if i % 6 == 5 and i < 240 else 3.0) for i, f in enumerate(files)}
    reihum = summen([files[k::6] for k in range(6)], dauer)
    parts, erwartet = ci.nach_dauer(files, 6, dauer, {})
    assert max(reihum) > 5 * min(reihum)
    assert max(erwartet) <= 1.05 * min(erwartet) and summen(parts, dauer) == erwartet
    assert sorted(f for p in parts for f in p) == files and all(p == sorted(p) for p in parts)


def test_wer_einen_teil_hat_bleibt_dort(ci):
    files = dateien(240)
    dauer = {f: 10.0 + i % 3 for i, f in enumerate(files)}
    parts, _ = ci.nach_dauer(files, 6, dauer, {})
    ort = {f: k for k, p in enumerate(parts) for f in p}
    schwankt = {f: s * (1.02 if i % 2 else 0.98) for i, (f, s) in enumerate(dauer.items())}
    neu = "tests/test_000a.py"                                # sortiert ganz vorn, verschob früher alle dahinter
    danach, _ = ci.nach_dauer(sorted(files + [neu]), 6, schwankt, ort)
    assert {f: k for k, p in enumerate(danach) for f in p if f != neu} == ort
    ohne = [f for f in files if f != files[7]]
    danach, _ = ci.nach_dauer(ohne, 6, dauer, ort)
    assert {f: k for k, p in enumerate(danach) for f in p} == {f: k for f, k in ort.items() if f != files[7]}


def test_zu_ungleich_wird_neu_verteilt(ci):
    files = dateien(24)
    dauer = dict.fromkeys(files, 10.0)
    schief = {f: (0 if i < 12 else 1 + i % 5) for i, f in enumerate(files)}
    _, erwartet = ci.nach_dauer(files, 6, dauer, schief)
    assert erwartet == [40.0] * 6


def test_ohne_messwert_zaehlt_das_mittel(ci):
    files = dateien(4)
    parts, erwartet = ci.nach_dauer(files, 2, {files[0]: 30.0, files[1]: 10.0}, {})
    # 30 | 10, dann die zwei ohne Messwert mit je 20: in den Teil mit 10 (wird 30), dann in den ersten (wird 50)
    assert erwartet == [50.0, 30.0] and parts == [[files[0], files[3]], [files[1], files[2]]]


@pytest.mark.parametrize("dauer", [{}, {"tests/test_000.py": 0.0}, {"tests/test_weg.py": 5.0}])
def test_ohne_brauchbare_messung_keine_verteilung(ci, dauer):
    assert ci.nach_dauer(dateien(3), 2, dauer, {}) is None


# ── Ablage ─────────────────────────────────────────────────────────────────────────────────────────────────────────
@pytest.fixture
def bereich(ci):
    root = ci.WS / "bereich"
    (root / "tests").mkdir(parents=True)
    for f in dateien(6):
        (root / f).write_text("")
    return root


@pytest.mark.parametrize("inhalt", [
    None, "", "{", "[]", '{"teile": 2}', '{"teile": 2, "dauer": [], "ort": {}}',
    '{"teile": 2, "dauer": {"tests/test_000.py": "x"}, "ort": {}}',
    '{"teile": 2, "dauer": {"tests/test_000.py": -1}, "ort": {}}',
    '{"teile": 2, "dauer": {"tests/test_000.py": NaN}, "ort": {}}',
    '{"teile": 2, "dauer": {"tests/test_000.py": 5}, "ort": {"tests/test_000.py": 2}}'])
def test_unlesbar_heisst_reihum_wie_frueher(ci, bereich, inhalt):
    if inhalt is not None:
        (ci.CI / "dauer" / "bereich.json").write_text(inhalt)
    out = io.StringIO()
    files = dateien(6)
    assert ci.split_files(bereich, bereich, 2, out) == [files[0::2], files[1::2]]
    assert "reihum" in out.getvalue()


def test_andere_zahl_der_teile_nimmt_nur_die_dauer(ci, bereich):
    files = dateien(6)
    (ci.CI / "dauer" / "bereich.json").write_text(json.dumps(
        {"teile": 2, "dauer": dict(zip(files, [60, 10, 10, 10, 10, 20])), "ort": dict.fromkeys(files, 1)}))
    parts = ci.split_files(bereich, bereich, 3, io.StringIO())
    assert parts[0] == [files[0]] and len(parts) == 3
    (ci.CI / "dauer" / "bereich.json").write_text(json.dumps(
        {"teile": 3, "dauer": dict(zip(files, [60, 10, 10, 10, 10, 20])), "ort": dict(zip(files, [0, 1, 1, 1, 2, 2]))}))
    assert ci.split_files(bereich, bereich, 2, io.StringIO()) == [[files[0]], files[1:]]


def test_teile_ohne_datei_entfallen(ci, bereich):
    files = dateien(6)
    (ci.CI / "dauer" / "bereich.json").write_text(json.dumps({"teile": 8, "dauer": dict.fromkeys(files, 1), "ort": {}}))
    assert sorted(ci.split_files(bereich, bereich, 8, io.StringIO())) == [[f] for f in files]


@pytest.mark.parametrize("befehl, ja", [
    (["python", "-m", "pytest", "-q"], True), (["sh", "-c", 'exec python -m pytest -q "$@"', "pytest"], True),
    (["npm", "test", "--"], False), (["pytest", "--junitxml=x"], False), (["pytest", "--junit-xml", "x"], False),
    (["pytest", "-p", "no:junitxml"], False)])
def test_nur_pytest_wird_gemessen(ci, befehl, ja):
    assert ci.messbar(befehl) is ja


# ── Der ganze Weg mit echtem pytest ────────────────────────────────────────────────────────────────────────────────
@pytest.fixture
def repo(ci):
    root = ci.WS / "echt"
    (root / "tests").mkdir(parents=True)
    (root / "tests/__init__.py").write_text("")
    (root / "tests/test_a.py").write_text("import time\ndef test_x():\n    time.sleep(0.6)\n")
    (root / "tests/test_b.py").write_text("import time\nclass TestK:\n    def test_y(self):\n        time.sleep(0.3)\n")
    (root / "tests/test_c.py").write_text("import time, pytest\n@pytest.mark.parametrize('n', [1, 2])\n"
                                          "def test_z(n):\n    time.sleep(0.15)\n")
    (root / "tests/test_d.py").write_text("import pytest\npytest.skip('hier nicht', allow_module_level=True)\n")
    return root


def rechnen(ci, root, lauf, befehl=None):
    out, tmp = io.StringIO(), ci.CI / "tmp" / lauf
    tmp.mkdir(parents=True)
    befehl = befehl or ["sh", "-c", 'exec "$0" -m pytest -q -p no:cacheprovider "$@"', sys.executable]
    umgebung = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST", "STUDIO"))}
    rc = ci.teile_rechnen(lauf, root, root, befehl, umgebung, tmp, 2, 60, out)
    return rc, out.getvalue()


def test_gruener_lauf_misst_und_der_naechste_nutzt_es(ci, repo):
    rc, aus = rechnen(ci, repo, "20261219-100000-000001")
    assert rc == 0 and "reihum" in aus and "gemerkt (4 Dateien)" in aus
    d = json.loads((ci.CI / "dauer/echt.json").read_text())
    assert d["ort"] == {"tests/test_a.py": 0, "tests/test_c.py": 0, "tests/test_b.py": 1, "tests/test_d.py": 1}
    assert 0.6 <= d["dauer"]["tests/test_a.py"] < 2 and 0.3 <= d["dauer"]["tests/test_b.py"] < 1.5
    assert 0.3 <= d["dauer"]["tests/test_c.py"] < 1.5 and d["dauer"]["tests/test_d.py"] < 0.1
    rc, aus = rechnen(ci, repo, "20261219-100000-000002")
    assert rc == 0 and "nach Dauer verteilt, erwartet" in aus and "ohne Messwert 0" in aus
    ort = json.loads((ci.CI / "dauer/echt.json").read_text())["ort"]
    assert ort["tests/test_a.py"] != ort["tests/test_b.py"] == ort["tests/test_c.py"]


def test_roter_lauf_merkt_nichts(ci, repo):
    (repo / "tests/test_b.py").write_text("def test_y():\n    assert 0\n")
    rc, aus = rechnen(ci, repo, "20261219-100000-000003")
    assert rc == 1 and "gemerkt" not in aus and not (ci.CI / "dauer/echt.json").exists()


def test_gescheiterte_messung_aendert_das_ergebnis_nicht(ci, repo, monkeypatch):
    alt = ci.CI / "dauer/echt.json"
    alt.write_text("vorher")
    monkeypatch.setattr(ci.ET, "parse", lambda p: (_ for _ in ()).throw(ci.ET.ParseError("kaputt")))
    rc, aus = rechnen(ci, repo, "20261219-100000-000004")
    assert rc == 0 and "nicht gemerkt (ParseError)" in aus and alt.read_text() == "vorher"


def test_anderer_befehl_laeuft_ohne_messung(ci, repo):
    rc, aus = rechnen(ci, repo, "20261219-100000-000005", ["sh", "-c", 'echo "$@"', "x"])
    assert rc == 0 and "junitxml" not in aus and "gemerkt" not in aus
