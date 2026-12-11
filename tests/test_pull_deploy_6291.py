"""#6291: pull-deploy.sh holt einen Zweig mit fertigen Dateien und schaltet ihn atomar live.

Geprüft mit einem lokalen Repo statt GitHub (git versteht Pfade als REPO_URL):
erste Fassung live, gleiche Fassung ändert nichts, neue Fassung schaltet um,
eine Fassung ohne index.html bricht ab und lässt die laufende stehen,
`gehalten` hält jedes Umschalten an, alte Fassungen werden auf KEEP gekürzt.
"""
import os
import subprocess
from pathlib import Path

SKRIPT = Path(__file__).resolve().parents[1] / "templates" / "pull-deploy" / "pull-deploy.sh"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
        env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
             "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"},
    ).stdout.strip()


def _quelle(tmp: Path) -> Path:
    repo = tmp / "quelle"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "deploy")
    return repo


def _fassung(repo: Path, inhalt: str | None) -> str:
    for f in repo.iterdir():
        if f.name != ".git":
            f.unlink()
    if inhalt is not None:
        (repo / "index.html").write_text(inhalt)
    (repo / "app.js").write_text(f"// {inhalt}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", f"build {inhalt}")
    return _git(repo, "rev-parse", "HEAD")


def _lauf(tmp: Path, repo: Path, keep: int = 5) -> subprocess.CompletedProcess:
    home = tmp / "home"
    (home / ".ssh").mkdir(parents=True, exist_ok=True)
    site = tmp / "site"
    (site / "releases").mkdir(parents=True, exist_ok=True)
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "REPO_URL": str(repo),
           "BRANCH": "deploy", "SITE_ROOT": str(site), "KEEP": str(keep)}
    return subprocess.run(["bash", str(SKRIPT)], env=env, capture_output=True, text=True)


def _live(tmp: Path) -> str:
    return os.path.basename(os.readlink(tmp / "site" / "current"))


def test_erste_fassung_geht_live(tmp_path):
    repo = _quelle(tmp_path)
    sha = _fassung(repo, "eins")
    r = _lauf(tmp_path, repo)
    assert r.returncode == 0, r.stderr
    assert _live(tmp_path) == sha
    assert (tmp_path / "site" / "current" / "stand.txt").read_text().strip() == sha
    assert (tmp_path / "site" / "current" / "index.html").read_text() == "eins"


def test_gleiche_fassung_aendert_nichts(tmp_path):
    repo = _quelle(tmp_path)
    _fassung(repo, "eins")
    _lauf(tmp_path, repo)
    r = _lauf(tmp_path, repo)
    assert r.returncode == 0, r.stderr
    assert "live:" not in r.stdout


def test_neue_fassung_schaltet_um(tmp_path):
    repo = _quelle(tmp_path)
    alt = _fassung(repo, "eins")
    _lauf(tmp_path, repo)
    neu = _fassung(repo, "zwei")
    r = _lauf(tmp_path, repo)
    assert r.returncode == 0, r.stderr
    assert _live(tmp_path) == neu
    assert (tmp_path / "site" / "releases" / alt).is_dir()


def test_ohne_index_bleibt_alte_fassung(tmp_path):
    repo = _quelle(tmp_path)
    alt = _fassung(repo, "eins")
    _lauf(tmp_path, repo)
    _fassung(repo, None)
    r = _lauf(tmp_path, repo)
    assert r.returncode != 0
    assert "index.html fehlt" in r.stderr
    assert _live(tmp_path) == alt


def test_gehalten_schaltet_nicht_um(tmp_path):
    repo = _quelle(tmp_path)
    alt = _fassung(repo, "eins")
    _lauf(tmp_path, repo)
    (tmp_path / "site" / "gehalten").touch()
    _fassung(repo, "zwei")
    r = _lauf(tmp_path, repo)
    assert r.returncode == 0, r.stderr
    assert _live(tmp_path) == alt


def test_alte_fassungen_werden_gekuerzt(tmp_path):
    repo = _quelle(tmp_path)
    for i in range(4):
        _fassung(repo, f"v{i}")
        assert _lauf(tmp_path, repo, keep=2).returncode == 0
    reste = [p for p in (tmp_path / "site" / "releases").iterdir() if not p.name.startswith(".")]
    assert len(reste) == 2
    assert _live(tmp_path) in {p.name for p in reste}
