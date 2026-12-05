"""Frozen evaluation inputs and append-only per-case measurements."""

import sqlalchemy as sa

from alembic import op

revision = "b1259e28f702"
down_revision = "93ab71c0d5e4"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "evaluation_runs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("dataset", sa.String(), nullable=False),
        sa.Column("dataset_hash", sa.String(), nullable=False),
        sa.Column("split", sa.String(), nullable=False),
        sa.Column("configurations", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("total", sa.Integer(), nullable=False),
        sa.Column("report", sa.JSON(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "evaluation_cases",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("evaluation_id", sa.String(), sa.ForeignKey("evaluation_runs.id"), nullable=False),
        sa.Column("case_key", sa.String(), nullable=False),
        sa.Column("configuration", sa.String(), nullable=False),
        sa.Column("case_id", sa.String(), sa.ForeignKey("cases.id"), nullable=False, unique=True),
        sa.Column("run_id", sa.String(), sa.ForeignKey("extraction_runs.id"), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("evaluation_id", "case_key", "configuration"),
    )
    op.create_table(
        "evaluation_results",
        sa.Column("id", sa.String(), sa.ForeignKey("evaluation_cases.id"), primary_key=True),
        sa.Column("evaluation_id", sa.String(), sa.ForeignKey("evaluation_runs.id"), nullable=False),
        sa.Column("report", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    for table in ("evaluation_cases", "evaluation_results"):
        op.create_index(f"ix_{table}_evaluation_id", table, ["evaluation_id"])
        for action in ("UPDATE", "DELETE"):
            op.execute(f"CREATE TRIGGER {table}_no_{action.lower()} BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT, 'immutable evaluation record'); END")
    op.execute("""CREATE TRIGGER evaluation_runs_inputs_immutable BEFORE UPDATE ON evaluation_runs
        WHEN NEW.dataset IS NOT OLD.dataset OR NEW.dataset_hash IS NOT OLD.dataset_hash
        OR NEW.split IS NOT OLD.split OR NEW.configurations IS NOT OLD.configurations
        OR NEW.total IS NOT OLD.total OR OLD.status IN ('completed', 'failed')
        BEGIN SELECT RAISE(ABORT, 'frozen evaluation inputs or final result'); END""")


def downgrade():
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT count(*) FROM evaluation_runs")):
        raise RuntimeError("Cannot discard persisted evaluation records.")
    op.drop_table("evaluation_results")
    op.drop_table("evaluation_cases")
    op.drop_table("evaluation_runs")
