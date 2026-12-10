"""Disconnect must win against authentication and queue responses already in flight.

Events hold real companion threads at network boundaries. This checks the user-
visible cancellation contract without timing sleeps, native codecs, or real accounts.
"""

from __future__ import annotations

import threading
from uuid import uuid4

import httpx
import pytest
from autoclip import companion as native


def start_thread(function):
    outcome = {"result": None, "error": None}

    def invoke():
        try:
            outcome["result"] = function()
        except BaseException as error:
            outcome["error"] = error

    thread = threading.Thread(target=invoke, daemon=True)
    thread.start()
    return thread, outcome


def join_thread(thread):
    thread.join(timeout=4)
    assert not thread.is_alive(), "Companion operation did not finish after cancellation"


@pytest.fixture
def isolated_companion(monkeypatch):
    values = {
        "api_origin": "https://api.autoclip.test",
        "supabase_url": "https://qa.supabase.co",
        "publishable_key": "sb_publishable_race_test_only",
        "website_url": "https://autoclip.test",
    }
    monkeypatch.setattr(native, "public_config", lambda: values)
    monkeypatch.setattr(
        native, "hardware_report", lambda: {"cpu_available": True, "gpu_available": False}
    )
    client = native.Companion()
    yield client, values
    client.disconnect()


def install_transport(monkeypatch, transport):
    factory = httpx.Client
    monkeypatch.setattr(
        native.httpx,
        "Client",
        lambda **kwargs: factory(transport=httpx.MockTransport(transport), **kwargs),
    )


def test_disconnect_cancels_an_auth_response_already_in_flight(isolated_companion, monkeypatch):
    client, _ = isolated_companion
    entered, release = threading.Event(), threading.Event()
    calls = []

    def transport(request):
        calls.append(request.url.path)
        assert request.url.path == "/auth/v1/user", "Canceled connection registered a device"
        entered.set()
        assert release.wait(4), "Test did not release authentication response"
        return httpx.Response(200, json={"id": str(uuid4())})

    install_transport(monkeypatch, transport)
    thread, outcome = start_thread(lambda: client.connect("temporary_user_access_token", "cpu"))
    try:
        assert entered.wait(2)
        assert client.disconnect()["connected"] is False
    finally:
        release.set()
        join_thread(thread)

    assert isinstance(outcome["error"], ValueError)
    assert "cancel" in str(outcome["error"]).lower()
    assert calls == ["/auth/v1/user"]
    assert not client._worker_token
    assert not client.status()["connected"]


def test_disconnect_discards_a_device_token_returned_by_pending_registration(
    isolated_companion, monkeypatch
):
    client, _ = isolated_companion
    uid, did = str(uuid4()), str(uuid4())
    entered, release = threading.Event(), threading.Event()
    started = []
    token = "acdevice_" + "n" * 43
    monkeypatch.setattr(native, "device_identity", lambda *_args, **_kwargs: did)
    monkeypatch.setattr(client, "_run", lambda: started.append(True))

    def transport(request):
        if request.url.path == "/auth/v1/user":
            return httpx.Response(200, json={"id": uid})
        assert request.url.path == "/v1/compute/devices"
        entered.set()
        assert release.wait(4), "Test did not release device registration"
        return httpx.Response(200, json={"device_id": did, "worker_token": token})

    install_transport(monkeypatch, transport)
    connect_thread, connect_outcome = start_thread(
        lambda: client.connect("temporary_user_access_token", "cpu")
    )
    disconnect_thread = None
    try:
        assert entered.wait(2)
        disconnect_thread, disconnect_outcome = start_thread(client.disconnect)
        # Disconnect signals cancellation before waiting for the registration lock.
        assert client._stop.wait(2)
    finally:
        release.set()
        join_thread(connect_thread)
        if disconnect_thread:
            join_thread(disconnect_thread)

    assert isinstance(connect_outcome["error"], ValueError)
    assert "cancel" in str(connect_outcome["error"]).lower()
    assert disconnect_outcome["error"] is None
    assert not started, "A disconnected registration started the polling thread"
    assert not client._worker_token
    assert token not in str(client.status())


def test_disconnect_prevents_execution_of_an_in_flight_claim(isolated_companion, monkeypatch):
    client, config = isolated_companion
    uid, did, jid = str(uuid4()), str(uuid4()), str(uuid4())
    entered, release = threading.Event(), threading.Event()
    executions = []
    client._config = config
    client._user_id, client._device_id = uid, did
    client._worker_token = "acdevice_" + "c" * 43
    monkeypatch.setattr(client, "_execute", lambda value: executions.append(value))

    def transport(request):
        assert request.url.path == f"/v1/compute/devices/{did}/claim"
        entered.set()
        assert release.wait(4), "Test did not release claim response"
        return httpx.Response(
            200,
            json={
                "job_id": jid,
                "lease_token": "lease-for-canceled-claim",
                "input": {"job_id": jid, "operation": "clip"},
            },
        )

    install_transport(monkeypatch, transport)
    worker = threading.Thread(target=client._run, daemon=True)
    client._thread = worker
    worker.start()
    disconnect_thread = None
    try:
        assert entered.wait(2)
        disconnect_thread, outcome = start_thread(client.disconnect)
        assert client._stop.wait(2)
    finally:
        release.set()
        join_thread(worker)
        if disconnect_thread:
            join_thread(disconnect_thread)

    assert outcome["error"] is None
    assert executions == [], "A response received after disconnect started media processing"
    assert not client._worker_token
    assert not client.status()["connected"]
