"""Disposable loopback PostgreSQL; imitates only Supabase-owned auth/storage tables."""

import os
import secrets
import shutil
import socket
import subprocess
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from cloud import store

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="session")
def pg(tmp_path_factory):
    binaries = {name: shutil.which(name) for name in ("initdb", "pg_ctl")}
    if not all(binaries.values()):
        pytest.skip("PostgreSQL initdb and pg_ctl are required")
    base = tmp_path_factory.mktemp("billing-pg")
    data = base / "db"
    password = secrets.token_hex(24)
    pw = base / "pw"
    pw.write_text(password)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    subprocess.run(
        [
            binaries["initdb"],
            "-D",
            str(data),
            "-U",
            "postgres",
            "-A",
            "scram-sha-256",
            "--pwfile",
            str(pw),
            "--no-locale",
            "--encoding=UTF8",
        ],
        capture_output=True,
        check=True,
    )
    pw.unlink()
    # All tests connect over loopback TCP. Disable Unix sockets so the same
    # disposable cluster works in rootless and Unix-socket-restricted runners.
    options = f"-h 127.0.0.1 -p {port}"
    if os.name != "nt":
        options += " -c unix_socket_directories=''"
    result = subprocess.run(
        [
            binaries["pg_ctl"],
            "-D",
            str(data),
            "-l",
            str(base / "server.log"),
            "-w",
            "-o",
            options,
            "start",
        ],
        # PostgreSQL's detached postmaster can inherit stdout/stderr pipes.
        # Capturing them here makes subprocess.communicate hang on Windows.
        # The separate server.log records startup failures on every OS.
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=60,
    )
    if result.returncode != 0:
        # Fail with the PostgreSQL server's actual startup failure instead of
        # reporting 70 unrelated tests as opaque CalledProcessError failures.
        log = base / "server.log"
        tail = log.read_text(errors="replace")[-1800:] if log.exists() else "no server.log"
        raise RuntimeError("Disposable test PostgreSQL could not start: " + tail)
    dsn = f"postgresql://postgres:{password}@127.0.0.1:{port}/postgres"
    try:
        with psycopg.connect(dsn, autocommit=True) as db:
            db.execute(
                "create role anon; create role authenticated; create role service_role;\n "
                "               create schema auth; create schema storage; create table "
                "auth.users(id uuid primary key);\n                create function "
                "auth.uid() returns uuid language sql stable as $$\n                  "
                "select nullif(current_setting('request.jwt.claim.sub',true),'')::uuid "
                "$$;\n                grant usage on schema auth,storage,public to "
                "authenticated;\n                create table storage.buckets(id text "
                "primary key,name text,public boolean,file_size_limit bigint);\n          "
                "      create table storage.objects(bucket_id text,name text,metadata "
                "jsonb);\n                alter table storage.objects enable row level "
                "security;\n                grant select on storage.objects to "
                "authenticated;\n            "
            )
            for mig in sorted((ROOT / "supabase" / "migrations").glob("*.sql")):
                db.execute(mig.read_text(encoding="utf8"))
            db.execute(
                sql.SQL("create role cloud_test login password {} in role autoclip_backend").format(
                    sql.Literal(password)
                )
            )
        yield dsn, dsn.replace("postgres:", "cloud_test:", 1)
    finally:
        subprocess.run(
            [binaries["pg_ctl"], "-D", str(data), "-m", "fast", "-w", "stop"],
            capture_output=True,
            check=True,
        )


@pytest.fixture
def tenants(pg, monkeypatch):
    admin, restricted = pg
    # Existing provider tests explicitly exercise the optional legacy transport.
    # CPU/local tests override these flags for the launch default.
    monkeypatch.setenv("AUTOCLIP_EDITING_BACKEND", "runpod")
    monkeypatch.setenv("AUTOCLIP_ENABLE_GENERATION", "1")
    monkeypatch.setenv("DATABASE_URL", restricted)
    for k in (
        "HIGGSFIELD_KEY",
        "STRIPE_API_KEY",
        "STRIPE_WEBHOOK_SECRET",
        "OPENAI_API_KEY",
        "RUNPOD_API_KEY",
        "GEMINI_API_KEY",
        "ANTHROPIC_API_KEY",
    ):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("CREDITS_HIGGSFIELD_VIDEO", "2")
    monkeypatch.setenv("CREDENTIAL_KEK", "MzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzM=")
    users = [uuid4(), uuid4()]
    with psycopg.connect(admin) as db:
        for uid in users:
            db.execute("insert into auth.users values(%s)", (uid,))
    with store.connection() as db:
        for uid in users:
            store.account(db, uid)
            db.execute(
                (
                    "update public.autoclip_accounts set "
                    "tier='regular',paid_until=now()+interval '1 "
                    "month',credits_available=20 where user_id=%s"
                ),
                (uid,),
            )
    return users
