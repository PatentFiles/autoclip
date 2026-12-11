"""Build the friend-shareable Windows/macOS launchers on Windows after npm run build.

Only runtime code, fonts, prompts and Vite's built assets enter the payload. A distributor
may explicitly supply a Google Desktop client JSON. Installed accounts, developer
credentials, .env files, workspaces, media, homes and Git metadata are never copied.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "packaging"
BACKEND = ROOT / "backend/autoclip"
ARTIFACTS = ("AutoClip-Windows-Setup.exe", "AutoClip-macOS-Installer.zip")
ASSET_SUFFIXES = {".js", ".css", ".ttf", ".woff", ".woff2", ".png", ".webp", ".svg", ".jpg", ".ico"}
WINDOWS_PREFIX = "2026.12.10-connected-editing-"


def payload_files():
    for name in ("pyproject.toml", "README.md", "LICENSE", "docs/social-connections.md"):
        yield ROOT / name
    yield from sorted(BACKEND.rglob("*.py"))
    yield from sorted((BACKEND / "prompts").glob("*.txt"))
    yield from sorted((BACKEND / "assets/fonts").glob("*.ttf"))
    for name in ("docker-compose.yaml", "development-sql.yaml", "LICENSE"):
        yield BACKEND / "assets/postiz" / name
    yield BACKEND / "assets/creative-studio.md"
    for relative in (
        "cloud/__init__.py",
        "cloud/music.py",
        "cloud/music_video.py",
        "cloud/rhythm.py",
        "cloud/worker/__init__.py",
        "cloud/worker/handler.py",
        "cloud/worker/production.py",
        "cloud/worker/studio.py",
    ):
        file = ROOT / relative
        if file.exists():
            yield file
    yield BACKEND / "static/index.html"
    for file in sorted((BACKEND / "static").rglob("*")):
        if file.is_file() and file.suffix.lower() in ASSET_SUFFIXES | {".mp3"}:
            yield file


def write_item(archive, name, data, executable=False):
    # Stable timestamps/order and explicit Unix permissions survive Windows zip creation.
    info = zipfile.ZipInfo(name, date_time=(2026, 12, 5, 0, 0, 0))
    info.create_system = 3
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = (0o100755 if executable else 0o100644) << 16
    archive.writestr(info, data)


def desktop_config(file):
    raw = json.loads(file.read_text(encoding="utf-8-sig"))
    desktop = raw.get("installed") if isinstance(raw, dict) else None
    client_id = desktop.get("client_id") if isinstance(desktop, dict) else None
    secret = desktop.get("client_secret") if isinstance(desktop, dict) else None
    if not (
        isinstance(client_id, str)
        and len(client_id) <= 256
        and re.fullmatch(r"[A-Za-z0-9_-]+\.apps\.googleusercontent\.com", client_id)
        and isinstance(secret, str)
        and 0 < len(secret) <= 256
        and secret.strip() == secret
    ):
        raise ValueError(
            "Supply an OAuth Desktop app client JSON, not user tokens or service account keys."
        )
    return json.dumps({"installed": {"client_id": client_id, "client_secret": secret}}).encode()


def build_payload(google_config, dropbox_app_key=None, x_client_id=None, workspace_config=None):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for file in payload_files():
            if file.is_symlink() or not file.resolve().is_relative_to(ROOT):
                raise ValueError(f"Unexpected packaging link: {file}")
            write_item(z, file.relative_to(ROOT).as_posix(), file.read_bytes())
        if dropbox_app_key:
            if not re.fullmatch(r"[a-zA-Z0-9_-]{5,150}", dropbox_app_key):
                raise ValueError("Supply a public Dropbox app key.")
            write_item(z, "backend/autoclip/assets/dropbox-app-key.txt", dropbox_app_key.encode())
        if x_client_id:
            if not re.fullmatch(r"[a-zA-Z0-9_-]{5,180}", x_client_id):
                raise ValueError("Supply a public X Native App client ID.")
            write_item(z, "backend/autoclip/assets/x-client-id.txt", x_client_id.encode())
        if google_config:
            write_item(
                z, "backend/autoclip/assets/google-desktop.json", desktop_config(google_config)
            )
        if workspace_config:
            raw = json.loads(workspace_config.read_text(encoding="utf-8-sig"))
            allowed = {"api_origin", "supabase_url", "publishable_key", "website_url"}
            if set(raw) != allowed:
                raise ValueError(
                    "Workspace config must contain only the four public connection fields."
                )
            from urllib.parse import urlsplit

            for name in allowed - {"publishable_key"}:
                url = urlsplit(raw[name])
                if (
                    url.scheme != "https"
                    or not url.hostname
                    or url.username
                    or url.password
                    or url.query
                    or url.fragment
                    or url.path not in {"", "/"}
                ):
                    raise ValueError("Use an HTTPS public workspace origin.")
            public_key = raw["publishable_key"]
            if not isinstance(public_key, str) or not public_key.startswith("sb_publishable_"):
                raise ValueError("Use a Supabase publishable key, never a server secret.")
            write_item(z, "backend/autoclip/assets/workspace.json", json.dumps(raw).encode())
        # Included podcast music is the same in the website and installed worker.
        for file in sorted((ROOT / "frontend/public/music").glob("*.mp3")):
            write_item(z, "cloud/music/" + file.name, file.read_bytes())
    return out.getvalue()


def build_mac(payload, destination):
    with zipfile.ZipFile(io.BytesIO(payload)) as app, zipfile.ZipFile(destination, "w") as mac:
        for name in app.namelist():
            write_item(mac, "app/" + name, app.read(name))
        for name in ("Install-AutoClip.command", "Launch-AutoClip"):
            data = (PKG / name).read_text(encoding="utf-8-sig").encode()
            write_item(mac, name, data, executable=True)
    with zipfile.ZipFile(destination) as mac:
        if mac.testzip():
            raise ValueError("Corrupt macOS archive")
        for name in ("Install-AutoClip.command", "Launch-AutoClip"):
            if mac.getinfo(name).external_attr >> 16 != 0o100755 or b"\r" in mac.read(name):
                raise ValueError(f"Invalid macOS executable permission or line ending in {name}")


def build_windows(payload, output, scratch):
    windir = Path(os.environ["WINDIR"]) / "Microsoft.NET"
    csc = next(
        (p for p in sorted(windir.glob("Framework*/v4.0.30319/csc.exe")) if p.exists()), None
    )
    if csc is None:
        raise FileNotFoundError(".NET Framework 4 C# compiler (csc.exe) was not found.")
    archive = scratch / "payload.zip"
    archive.write_bytes(payload)
    template = (PKG / "AutoClipSetup.cs").read_text(encoding="utf-8-sig")
    if template.count("__PAYLOAD_VERSION__") != 1:
        raise ValueError("The C# launcher marker is missing.")
    version = WINDOWS_PREFIX + hashlib.sha256(payload + template.encode()).hexdigest()[:16]
    source = scratch / "AutoClipSetup.cs"
    source.write_text(template.replace("__PAYLOAD_VERSION__", version), encoding="utf-8-sig")
    subprocess.run(
        [
            str(csc),
            "/nologo",
            "/optimize+",
            "/target:exe",
            "/reference:System.IO.Compression.dll",
            "/reference:System.IO.Compression.FileSystem.dll",
            "/out:" + str(output),
            "/resource:" + str(archive) + ",AutoClip.Payload",
            str(source),
        ],
        check=True,
    )
    subprocess.run([str(output), "--verify"], check=True, timeout=30, stdin=subprocess.DEVNULL)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--google-desktop-client", type=Path)
    parser.add_argument(
        "--dropbox-app-key", help="Public Dropbox app key for the desktop OAuth flow"
    )
    parser.add_argument("--x-client-id", help="Public X Native App client ID for desktop OAuth")
    parser.add_argument(
        "--workspace-config",
        type=Path,
        help="JSON containing only public API, website, and Supabase sign-in settings",
    )
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("Run this release build on Windows. The macOS archive is assembled there too.")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    payload = build_payload(
        args.google_desktop_client, args.dropbox_app_key, args.x_client_id, args.workspace_config
    )
    # Verify both staged artifacts before replacing the previous release.
    with tempfile.TemporaryDirectory(dir=output, prefix="build-") as staging:
        stage = Path(staging)
        build_windows(payload, stage / ARTIFACTS[0], stage)
        build_mac(payload, stage / ARTIFACTS[1])
        for name in ARTIFACTS:
            os.replace(stage / name, output / name)
            print(name, hashlib.sha256((output / name).read_bytes()).hexdigest())


if __name__ == "__main__":
    main()
