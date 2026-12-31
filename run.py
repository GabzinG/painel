"""Opens a sealed bundle and runs what is inside. Without the key there is nothing to read here.

    python run.py pack <folder>      seal the project into the folder that goes to GitHub
    python run.py unpack <folder>    get the whole project back (asks for RADAR_KEY in the environment)
    python run.py restore            on a new PC, from the clone: puts everything back in ~/.claude
    python run.py ci                 what the scheduled job does
"""
import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import zlib
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ROOT = Path(__file__).resolve().parent
KEEP = ["radar", "site", "tests", "claude_use.py", "photos.py", "read_radar.py", "run.py", "requirements.txt", "README.md", "CLAUDE.md", ".gitignore", ".claude/launch.json", "publish", "config.local.json", "brain", "pc", "art"]
SKIP = ("__pycache__", ".enc.json", "data.json")


def lock(raw: bytes, key: str) -> bytes:
    nonce = os.urandom(12)
    return nonce + AESGCM(hashlib.sha256(key.encode()).digest()).encrypt(nonce, zlib.compress(raw, 6), None)


def unlock(box: bytes, key: str) -> bytes:
    return zlib.decompress(AESGCM(hashlib.sha256(key.encode()).digest()).decrypt(box[:12], box[12:], None))


def gather():
    """What was learned lives outside the project, in ~/.claude. It goes into the bundle too, or a formatted PC would lose it."""
    home, brain = Path.home() / ".claude", ROOT / "brain"
    skill = home / "skills" / "radar-mapas"
    if not (skill / "SKILL.md").exists():
        return
    shutil.rmtree(brain, ignore_errors=True)
    shutil.copytree(skill, brain, ignore=shutil.ignore_patterns("__pycache__"))
    (brain / "memoria").mkdir(exist_ok=True)
    for p in sorted(home.glob("projects/*/memory/radar-*.md"), key=lambda p: p.stat().st_mtime):  # the newest one wins
        shutil.copyfile(p, brain / "memoria" / p.name)


def restore(key: str):
    """Never overwrites what is already on the PC, except the project folder itself, which comes from the bundle."""
    home = Path.home() / ".claude"
    app, skill, conf = home / "radar" / "app", home / "skills" / "radar-mapas", home / "radar" / "config.json"
    unpack(app, key)
    for p in (app / "brain").rglob("*"):
        to = skill / p.relative_to(app / "brain")
        if p.is_file() and not to.exists():
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, to)
    if not conf.exists():
        conf.write_text(json.dumps({"panel_url": json.loads((app / "config.local.json").read_text("utf8"))["panel_url"], "panel_key": key, "repo": str(ROOT)}, indent=1), encoding="utf8")
    sys.path.insert(0, str(app))
    from read_radar import unseal
    (app / "data").mkdir(exist_ok=True)
    for name in ("photos", "claude", "followers"):
        box, to = ROOT / f"{name}.enc.json", app / "data" / f"{name}.json"
        if box.exists() and not to.exists():
            got = unseal(json.loads(box.read_text("utf8")), key)
            to.write_text(json.dumps(got if name != "claude" else {**got.get("state", {}), "since": time.time()}), encoding="utf8")
    print("Pronto. Falta criar o ambiente e a tarefa diária: os passos estão em", app / "CLAUDE.md")


def pack(out: Path):
    gather()
    key = json.loads((ROOT / "config.local.json").read_text("utf8"))["panel_key"]
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name in KEEP:
            for p in sorted((ROOT / name).rglob("*")) if (ROOT / name).is_dir() else [ROOT / name]:
                if p.is_file() and not any(s in str(p) for s in SKIP):
                    info = tarfile.TarInfo(p.relative_to(ROOT).as_posix())
                    info.size = p.stat().st_size
                    tar.addfile(info, io.BytesIO(p.read_bytes()))
    out.mkdir(parents=True, exist_ok=True)
    (out / "bundle.enc").write_bytes(lock(buf.getvalue(), key))
    for p in (ROOT / "publish").rglob("*"):
        if p.is_file():
            to = out / p.relative_to(ROOT / "publish")
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, to)
    for name in ("run.py", "requirements.txt"):
        shutil.copyfile(ROOT / name, out / name)
    print("bundle", round((out / "bundle.enc").stat().st_size / 1024), "KB")


def unpack(out: Path, key: str):
    with tarfile.open(fileobj=io.BytesIO(unlock((ROOT / "bundle.enc").read_bytes(), key))) as tar:
        tar.extractall(out, filter="data")


def ci(key: str) -> int:
    start, work, state = time.time(), ROOT / "work", ROOT / "state.enc"
    unpack(work, key)
    (work / "data").mkdir(exist_ok=True)
    if state.exists():
        (work / "data" / "radar.db").write_bytes(unlock(state.read_bytes(), key))
    sealed = ("memory.enc.json", "claude.enc.json", "photos.enc.json", "followers.enc.json")
    for name in sealed:
        if (ROOT / name).exists():
            shutil.copyfile(ROOT / name, work / name)
    env = {**os.environ, "RADAR_BUILD": hashlib.sha256((ROOT / "bundle.enc").read_bytes()).hexdigest()[:7], "PYTHONIOENCODING": "utf-8"}
    env.pop("RADAR_KEY", None)
    done, done_main = None, ""
    for module in (["radar.main", *sys.argv[2:]], ["radar.pack"]):
        done = subprocess.run([sys.executable, "-m", *module], cwd=work, env=env, capture_output=True, text=True, encoding="utf8", errors="replace")
        done_main = done_main or done.stdout
        if done.returncode:
            break
    if done.returncode:  # the reason, for whoever has the key
        print("failed", base64.b64encode(lock((done.stdout[-3000:] + done.stderr[-6000:]).encode(), key)).decode())
        return 1
    state.write_bytes(lock((work / "data" / "radar.db").read_bytes(), key))
    if (work / "memory.enc.json").exists():
        shutil.copyfile(work / "memory.enc.json", ROOT / "memory.enc.json")
    shutil.copytree(work / "public", ROOT / "public", dirs_exist_ok=True)
    print("\n".join(re.findall(r"^  [a-z, ]+ \d+s$", done_main, re.M)))  # how long each part took, nothing else
    print("ok", round(time.time() - start), "s")
    return 0


if __name__ == "__main__":
    what = sys.argv[1]
    if what == "pack":
        pack(Path(sys.argv[2]).resolve())
    else:
        secret = os.environ.get("RADAR_KEY", "").strip()
        if not secret:
            sys.exit("RADAR_KEY is not set")
        sys.exit(ci(secret) if what == "ci" else restore(secret) if what == "restore" else unpack(Path(sys.argv[2]).resolve(), secret))
