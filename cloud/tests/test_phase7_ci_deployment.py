"""Phase 7 Linux/Windows CI deployment assumptions that previously broke.

These static checks guard the exact configuration omissions; the *actual*
Docker build and genuine-media run still execute in GitHub Actions.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_docker_build_includes_authoritative_pricing_catalog():
    docker = (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
    assert (ROOT / "catalog" / "pricing.json").is_file()
    assert (
        docker.index("COPY catalog/ ./catalog/")
        < docker.index("COPY docs/ ./docs/")
        < docker.index("COPY frontend/ ./frontend/")
        < docker.index("RUN npm run build")
    )
    # Profiles imports this markdown guide with a ?raw Vite import.
    assert (ROOT / "docs" / "social-connections.md").is_file()
    assert not any(
        line == "catalog" or line == "catalog/"
        for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    )


def test_cloud_security_ci_imports_root_package_with_python_module():
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "uv run --no-sync python -m pytest cloud/tests cloud/worker -q" in ci
    assert "uv run --no-sync pytest cloud/tests cloud/worker -q" not in ci
    # Latest hosted Ubuntu may ship PG18 without a PG17 apt package;
    # exercise the available disposable version and print it explicitly.
    assert "sudo apt-get install -y postgresql ffmpeg" in ci
    assert "find /usr/lib/postgresql -name initdb -type f" in ci
    assert '"$PG_BIN" --version' in ci


def test_linux_headless_face_processing_dependencies_present():
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "media-e2e:" in ci
    for required in ("libegl1", "libgles2", "libgl1", "libglib2.0-0", "libgomp1"):
        assert required in ci, f"Missing Linux MediaPipe dependency {required}"
    desktop = (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
    cpu = (ROOT / "cloud" / "worker" / "Dockerfile").read_text(encoding="utf-8")
    gpu = (ROOT / "cloud" / "worker" / "Dockerfile.gpu").read_text(encoding="utf-8")
    for image in (desktop, cpu, gpu):
        assert "libegl1" in image and "libgles2" in image
