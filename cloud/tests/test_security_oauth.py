"""OAuth callback replay protection and encrypted refresh token tests."""

from uuid import uuid4

import pytest
from fastapi import HTTPException

from cloud import integrations, store
from cloud.core import envelope


def pending(uid, state, provider="drive"):
    with store.connection() as db:
        db.execute(
            "insert into autoclip_private.oauth_states"
            "(state_hash,user_id,provider,code_verifier,expires_at)"
            " values(%s,%s,%s,'test-verifier',now()+interval '10 minutes')",
            (integrations.secure_hash(state), uid, provider),
        )


def test_oauth_state_not_replayed_after_failed_network_exchange(tenants, monkeypatch):
    owner = tenants[0]
    state = "opaque-secret-test-state-" + str(uuid4())
    pending(owner, state)
    monkeypatch.setattr(integrations, "web_origin", lambda: "https://autoclip.bolt.host")

    def decline(*_args):
        raise HTTPException(502, "Provider unavailable.")

    monkeypatch.setattr(integrations, "exchange_code", decline)
    with pytest.raises(HTTPException) as first:
        integrations.finish_authorization(state, "invalid-provider-code", None)
    assert first.value.status_code == 502

    # The failed attempt has already permanently consumed the state.
    with store.connection() as db:
        assert (
            db.execute(
                "select count(*) as n from autoclip_private.oauth_states where state_hash=%s",
                (integrations.secure_hash(state),),
            ).fetchone()["n"]
            == 0
        )
    with pytest.raises(HTTPException) as again:
        integrations.finish_authorization(state, "retry", None)
    assert again.value.status_code == 400


def test_oauth_declined_state_consumed_and_redirect_locked(tenants, monkeypatch):
    owner = tenants[0]
    state = "declined-secret-" + str(uuid4())
    pending(owner, state, "youtube")
    monkeypatch.setattr(integrations, "web_origin", lambda: "https://autoclip.bolt.host")
    assert integrations.finish_authorization(state, None, "access_denied") == (
        "https://autoclip.bolt.host/#/integrations?connected=error"
    )
    with pytest.raises(HTTPException) as exc:
        integrations.finish_authorization(state, "forged-code", None)
    assert exc.value.status_code == 400


def test_successful_oauth_keeps_refresh_tokens_private(tenants, monkeypatch):
    owner = tenants[0]
    state = "success-secret-" + str(uuid4())
    pending(owner, state)
    monkeypatch.setattr(integrations, "web_origin", lambda: "https://autoclip.bolt.host")
    monkeypatch.setattr(
        integrations,
        "exchange_code",
        lambda *_args: {
            "access_token": "access-for-test",
            "refresh_token": "refresh-for-test",
            "expires_in": 3600,
            "scope": "test.readonly",
        },
    )
    monkeypatch.setattr(
        integrations,
        "public_label",
        lambda *_args: ("Test user", "external-id"),
    )
    result = integrations.finish_authorization(state, "valid-code", None)
    assert result.endswith("/#/integrations?connected=drive")

    with store.connection() as db:
        saved = db.execute(
            "select ciphertext from autoclip_private.oauth_tokens "
            "where user_id=%s and provider='drive'",
            (owner,),
        ).fetchone()
        assert saved
        assert b"refresh-for-test" not in bytes(saved["ciphertext"])
        assert b"access-for-test" not in bytes(saved["ciphertext"])
        unsealed = envelope(owner, "oauth:drive", blob=saved["ciphertext"])
        assert "refresh-for-test" in unsealed
        status = db.execute(
            "select connection_status from public.autoclip_connections "
            "where user_id=%s and provider='drive'",
            (owner,),
        ).fetchone()
        assert status["connection_status"] == "connected"
