"""#6123: ./devops aus setup-devops.sh muss in jedem Klon laufen.

setup-devops.sh ersetzt Platzhalter nur unter .devops/ und .github/workflows/.
Der Wrapper templates/root/devops landet im Repo-Root und behielt deshalb
REPO_ROOT="{{REPO_ROOT}}"; jeder Befehl brach mit "No such file or directory" ab.
Der Wrapper soll sein Repo selbst finden, auch nach einem Umzug des Klons.
"""
import shutil
import subprocess
from pathlib import Path

STARTER = Path(__file__).resolve().parents[1]
SETUP = STARTER / "scripts" / "setup-devops.sh"

STUB = "#!/usr/bin/env bash\necho \"stub-ok $(pwd -P)\"\n"


def _einrichten(ziel: Path) -> None:
    ziel.mkdir(parents=True)
    (ziel / "package.json").write_text('{"name": "probe", "scripts": {"build": "true"}}\n')
    subprocess.run(
        ["bash", str(SETUP), "--target", str(ziel), "--non-interactive"],
        check=True, capture_output=True, text=True,
    )
    stub = ziel / ".devops" / "scripts" / "build-local.sh"
    stub.write_text(STUB)
    stub.chmod(0o755)


def _devops_build(repo: Path, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run([str(repo / "devops"), "build"], cwd=cwd, capture_output=True, text=True)


def test_wrapper_hat_keinen_platzhalter(tmp_path):
    repo = tmp_path / "probe"
    _einrichten(repo)
    assert "{{" not in (repo / "devops").read_text()


def test_wrapper_laeuft_aus_fremdem_verzeichnis(tmp_path):
    repo = tmp_path / "probe"
    _einrichten(repo)
    r = _devops_build(repo, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert "stub-ok" in r.stdout


def test_wrapper_laeuft_nach_umzug_des_klons(tmp_path):
    repo = tmp_path / "probe"
    _einrichten(repo)
    neu = tmp_path / "anderswo" / "probe"
    neu.parent.mkdir()
    shutil.move(str(repo), str(neu))
    r = _devops_build(neu, cwd=Path("/"))
    assert r.returncode == 0, r.stderr
    assert "stub-ok" in r.stdout


def test_npm_skripte_ohne_platzhalter():
    for name in ("version-bump.sh", "publish-npm.sh"):
        text = (STARTER / "templates" / "devops-npm" / "scripts" / name).read_text()
        assert 'REPO_ROOT="{{REPO_ROOT}}"' not in text, name
