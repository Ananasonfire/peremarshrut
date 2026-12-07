"""Dispatch snapshots, append-only audit and leased planning jobs."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0001_dispatch"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "shifts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("initial", JSONB(), nullable=False),
        sa.Column("state", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "shift_history",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "shift_id", sa.Uuid(), sa.ForeignKey("shifts.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("actor", sa.String(24), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_history_shift_id", "shift_history", ["shift_id", "id"])
    op.create_table(
        "plan_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "shift_id", sa.Uuid(), sa.ForeignKey("shifts.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("strategy", sa.String(12), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("state", JSONB(), nullable=False),
        sa.Column("plan", JSONB(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("decision", sa.String(12), nullable=True),
        sa.Column("compute_ms", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "shift_id", "revision", "strategy", name="uq_job_shift_revision_strategy"
        ),
        sa.CheckConstraint("attempts >= 0 AND attempts <= 3", name="ck_job_attempts"),
        sa.CheckConstraint(
            "status IN ('queued','running','ready','stale','failed')", name="ck_job_status"
        ),
        sa.CheckConstraint("decision IN ('accepted','rejected')", name="ck_job_decision"),
    )
    op.create_index("ix_jobs_claim", "plan_jobs", ["status", "created_at"])
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dispatch_app') THEN
                GRANT USAGE ON SCHEMA public TO dispatch_app;
                GRANT SELECT, INSERT, UPDATE ON shifts, plan_jobs TO dispatch_app;
                GRANT SELECT, INSERT ON shift_history TO dispatch_app;
                GRANT USAGE ON SEQUENCE shift_history_id_seq TO dispatch_app;
            END IF;
        END $$
    """)


def downgrade() -> None:
    op.drop_table("plan_jobs")
    op.drop_table("shift_history")
    op.drop_table("shifts")
