"""Phase 6: physically exercise logical backup -> new database restore.

The backup source is the disposable PostgreSQL fixture, NEVER Supabase live.
The test creates a second short-lived database inside that isolated cluster,
restores all schemas including RLS, foreign keys and synthetic customer rows,
compares integrity, then drops only that throwaway test database. This cannot
certify Supabase's managed daily backup/PITR retention or Storage object bytes.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql


def _connection_env(dsn: str, database: str | None = None) -> dict[str, str]:
    from urllib.parse import unquote

    parts = urlsplit(dsn)
    return {
        **os.environ,
        "PGHOST": parts.hostname or "127.0.0.1",
        "PGPORT": str(parts.port or 5432),
        "PGUSER": unquote(parts.username or "postgres"),
        "PGPASSWORD": unquote(parts.password or ""),
        "PGDATABASE": database or parts.path.lstrip("/"),
        "PGCONNECT_TIMEOUT": "5",
    }


def test_disaster_restore_preserves_tenant_data_and_database_policies(pg, tmp_path):
    dump = shutil.which("pg_dump")
    restore = shutil.which("pg_restore")
    if not (dump and restore):
        pytest.skip("Postgres pg_dump and pg_restore are required for this drill")

    admin = pg[0]
    owner, project = uuid4(), uuid4()
    newdb = "autoclip_recovery_" + uuid4().hex[:14]
    with psycopg.connect(admin) as db:
        db.execute("insert into auth.users(id) values(%s)", (owner,))
        db.execute(
            "insert into public.autoclip_projects "
            "(id,user_id,title,kind,status) "
            "values(%s,%s,'Phase6 restore proof','clips','draft')",
            (project, owner),
        )

    backup_path = tmp_path / "all_schemas.backup"
    source_env = _connection_env(admin)

    # Dump snapshot from the disposable local test cluster, not from the
    # user's Supabase database and not from any commercial service.
    subprocess.run(
        [dump, "--format=custom", "--no-owner", "--no-acl", "--file", str(backup_path)],
        env=source_env,
        capture_output=True,
        check=True,
        timeout=90,
    )
    assert backup_path.is_file() and backup_path.stat().st_size > 20_000

    with psycopg.connect(admin, autocommit=True) as db:
        db.execute(sql.SQL("create database {}").format(sql.Identifier(newdb)))

    restored_env = _connection_env(admin, database=newdb)
    try:
        result = subprocess.run(
            [
                restore,
                "--no-owner",
                "--no-acl",
                "--exit-on-error",
                "--dbname",
                newdb,
                str(backup_path),
            ],
            env=restored_env,
            capture_output=True,
            text=True,
            timeout=100,
            check=False,
        )
        assert result.returncode == 0, "Disposable restore failed: " + result.stderr[-700:]
        with psycopg.connect(admin, dbname=newdb) as restored:
            rows = restored.execute(
                "select id,user_id,title,status from public.autoclip_projects where id=%s",
                (project,),
            ).fetchall()
            assert rows == [(project, owner, "Phase6 restore proof", "draft")]
            account = restored.execute("select id from auth.users where id=%s", (owner,)).fetchone()
            assert account == (owner,)
            assert (
                restored.execute(
                    "select count(*) from pg_constraint "
                    "where conname='autoclip_render_link_job_same_owner' "
                    "and convalidated"
                ).fetchone()[0]
                == 1
            )
            assert (
                restored.execute(
                    "select c.relrowsecurity from pg_class c "
                    "where c.oid='public.autoclip_projects'::regclass"
                ).fetchone()[0]
                is True
            )
            assert (
                restored.execute(
                    "select to_regclass('autoclip_private.webhook_events')"
                ).fetchone()[0]
                is not None
            )
    finally:
        # Explicit test-only drop of the newly created isolated target DB.
        # The original disposable source is not modified by restoration.
        with psycopg.connect(admin, autocommit=True) as db:
            db.execute(
                sql.SQL("drop database if exists {} with (force)").format(sql.Identifier(newdb))
            )
