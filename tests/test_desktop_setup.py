from autoclip import config, paths
from autoclip import desktop_setup as setup


def test_initial_api_only_selection_skips_ollama_and_survives_upgrade(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _: "2")
    setup.choose()
    assert config.load().active_provider == "anthropic"
    assert setup.local_model() == ""
    old = paths.config_path().read_bytes()
    monkeypatch.setenv("AUTOCLIP_SETUP_PROVIDER", "ollama")
    setup.choose()
    assert old == paths.config_path().read_bytes()


def test_local_default_and_user_managed_endpoint(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _: "")
    setup.choose()
    assert setup.local_model() == "qwen3:4b-instruct-2507-q4_K_M"
    settings = config.load()
    settings.provider().base_url = "http://192.0.2.1:11434"
    config.save(settings)
    assert setup.local_model() == ""
    settings.provider().base_url = "http://localhost:11434"
    settings.provider().model = "another:small"
    config.save(settings)
    assert setup.local_model() == "another:small"


def test_google_installer_filters_config_and_rejects_token_payload(tmp_path):
    import json
    import runpy
    from pathlib import Path

    import pytest

    sanitize = runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "packaging/build_release.py")
    )["desktop_config"]
    file = tmp_path / "client.json"
    values = {
        "client_id": "public-example.apps.googleusercontent.com",
        "client_secret": "desktop-client-value",
    }
    file.write_text(
        json.dumps({"installed": {**values, "refresh_token": "private"}, "access_token": "private"})
    )
    assert json.loads(sanitize(file)) == {"installed": values}
    for wrong in (
        {"type": "authorized_user", "refresh_token": "private"},
        {"installed": {**values, "client_secret": {"refresh_token": "private"}}},
    ):
        file.write_text(json.dumps(wrong))
        with pytest.raises(ValueError):
            sanitize(file)
