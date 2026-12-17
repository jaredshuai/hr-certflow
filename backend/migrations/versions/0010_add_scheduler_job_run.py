"""add scheduler_job_run ledger for managed k3s CronJob triggers

Business-PG idempotency and execution ledger for the managed k3s CronJob
contract (shared-k3s-v1/company-cronjob-scheduler-standard.md §3.1).
Additive only: existing tables and indexes are untouched.

Revision ID: 0010_add_scheduler_job_run
Revises: 0009_one_open_reminder_task
Create Date: 2026-12-17 00:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010_add_scheduler_job_run"
down_revision: str | None = "0009_one_open_reminder_task"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "scheduler_job_run",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("job_name", sa.Text(), nullable=False),
        sa.Column("system_name", sa.Text(), nullable=False),
        sa.Column("env", sa.Text(), nullable=False),
        sa.Column("trigger_type", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.Text(), server_default=sa.text("'PENDING'"), nullable=False),
        sa.Column("attempt", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("lease_owner", sa.Text(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "summary",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("request_digest", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("job_name", "idempotency_key", name="scheduler_job_run_key"),
        sa.UniqueConstraint("run_id", name="scheduler_job_run_id_key"),
        sa.CheckConstraint("env IN ('dev', 'release')", name="scheduler_job_run_env_check"),
        sa.CheckConstraint(
            "trigger_type IN ('scheduled', 'manual')",
            name="scheduler_job_run_trigger_type_check",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED', 'SKIPPED')",
            name="scheduler_job_run_status_check",
        ),
        sa.CheckConstraint(
            "duration_ms IS NULL OR duration_ms >= 0",
            name="scheduler_job_run_duration_check",
        ),
    )
    op.create_index(
        "scheduler_job_run_recent_idx",
        "scheduler_job_run",
        ["job_name", "scheduled_at"],
    )
    op.create_index(
        "scheduler_job_run_active_idx",
        "scheduler_job_run",
        ["status", "lease_expires_at"],
    )
    op.create_index(
        "scheduler_job_run_failed_idx",
        "scheduler_job_run",
        ["job_name", "finished_at"],
        postgresql_where=sa.text("status = 'FAILED'"),
    )
    op.create_index(
        "scheduler_job_run_single_flight_idx",
        "scheduler_job_run",
        ["job_name"],
        unique=True,
        postgresql_where=sa.text("status = 'RUNNING'"),
    )


def downgrade() -> None:
    op.drop_index("scheduler_job_run_single_flight_idx", table_name="scheduler_job_run")
    op.drop_index("scheduler_job_run_failed_idx", table_name="scheduler_job_run")
    op.drop_index("scheduler_job_run_active_idx", table_name="scheduler_job_run")
    op.drop_index("scheduler_job_run_recent_idx", table_name="scheduler_job_run")
    op.drop_table("scheduler_job_run")
