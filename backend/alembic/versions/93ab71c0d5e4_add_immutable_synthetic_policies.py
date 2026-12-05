"""Immutable synthetic policy sources, requirements and sealed run snapshots."""

import sqlalchemy as sa

from alembic import op

revision = "93ab71c0d5e4"
down_revision = "46e2e122c84c"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "policy_documents",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("policy_key", sa.String(), nullable=False, unique=True),
        sa.Column("active_version_id", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["active_version_id", "id"],
            ["policy_versions.id", "policy_versions.document_id"],
            name="fk_policy_active_version",
        ),
    )
    op.create_table(
        "policy_versions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("document_id", sa.String(), sa.ForeignKey("policy_documents.id"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("declared_version", sa.String(), nullable=False),
        sa.Column("service", sa.String(), nullable=False),
        sa.Column("payer", sa.String(), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("original_name", sa.String(), nullable=False),
        sa.Column("sha256", sa.String(), nullable=False),
        sa.Column("storage_key", sa.String(), nullable=False, unique=True),
        sa.Column("media_type", sa.String(), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("source_text", sa.Text(), nullable=False),
        sa.Column("text_sha256", sa.String(), nullable=False),
        sa.Column("provenance", sa.JSON(), nullable=False),
        sa.Column("parser_version", sa.String(), nullable=False),
        sa.Column("index_status", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("document_id", "version"),
        sa.UniqueConstraint("id", "document_id"),
        sa.CheckConstraint("version > 0"),
    )
    for column in ("document_id", "service", "payer"):
        op.create_index(f"ix_policy_versions_{column}", "policy_versions", [column])
    op.create_table(
        "policy_chunks",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "policy_version_id", sa.String(), sa.ForeignKey("policy_versions.id"), nullable=False
        ),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("source_start", sa.Integer(), nullable=False),
        sa.Column("source_end", sa.Integer(), nullable=False),
        sa.Column("source_text_sha256", sa.String(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.UniqueConstraint("id", "policy_version_id"),
        sa.UniqueConstraint("policy_version_id", "source_start"),
        sa.CheckConstraint("source_start >= 0 AND source_end > source_start"),
    )
    op.create_index("ix_policy_chunks_policy_version_id", "policy_chunks", ["policy_version_id"])
    op.create_table(
        "policy_requirements",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "policy_version_id", sa.String(), sa.ForeignKey("policy_versions.id"), nullable=False
        ),
        sa.Column("chunk_id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("target", sa.String(), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("source_start", sa.Integer(), nullable=False),
        sa.Column("source_end", sa.Integer(), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["chunk_id", "policy_version_id"],
            ["policy_chunks.id", "policy_chunks.policy_version_id"],
        ),
        sa.CheckConstraint("kind IN ('document', 'field', 'unsupported')"),
        sa.CheckConstraint("source_start >= 0 AND source_end > source_start"),
    )
    op.create_index(
        "ix_policy_requirements_policy_version_id", "policy_requirements", ["policy_version_id"]
    )
    op.create_table(
        "run_policy_snapshots",
        sa.Column("run_id", sa.String(), sa.ForeignKey("extraction_runs.id"), primary_key=True),
        sa.Column("version_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "run_policies",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("run_id", sa.String(), sa.ForeignKey("extraction_runs.id"), nullable=False),
        sa.Column(
            "policy_document_id", sa.String(), sa.ForeignKey("policy_documents.id"), nullable=False
        ),
        sa.Column(
            "policy_version_id", sa.String(), sa.ForeignKey("policy_versions.id"), nullable=False
        ),
        sa.UniqueConstraint("run_id", "policy_version_id"),
        sa.UniqueConstraint("run_id", "policy_document_id"),
        sa.ForeignKeyConstraint(
            ["policy_version_id", "policy_document_id"],
            ["policy_versions.id", "policy_versions.document_id"],
        ),
    )
    op.create_index("ix_run_policies_run_id", "run_policies", ["run_id"])
    for table in (
        "policy_versions",
        "policy_chunks",
        "policy_requirements",
        "run_policies",
        "run_policy_snapshots",
    ):
        for action in ("UPDATE", "DELETE"):
            op.execute(f"""CREATE TRIGGER {table}_no_{action.lower()}
                BEFORE {action} ON {table} BEGIN
                SELECT RAISE(ABORT, 'immutable policy record'); END""")
    op.execute("""CREATE TRIGGER policy_documents_no_delete BEFORE DELETE ON policy_documents
        BEGIN SELECT RAISE(ABORT, 'immutable policy identity'); END""")
    op.execute("""CREATE TRIGGER policy_documents_identity BEFORE UPDATE ON policy_documents
        WHEN NEW.id IS NOT OLD.id OR NEW.policy_key IS NOT OLD.policy_key
             OR NEW.created_at IS NOT OLD.created_at
        BEGIN SELECT RAISE(ABORT, 'immutable policy identity'); END""")
    op.execute("""CREATE TRIGGER policy_documents_forward_only BEFORE UPDATE OF active_version_id ON policy_documents
        WHEN NEW.active_version_id IS NOT OLD.active_version_id AND (
            NEW.active_version_id IS NULL OR
            NOT EXISTS (SELECT 1 FROM policy_versions v WHERE v.id = NEW.active_version_id
                AND v.document_id = NEW.id AND v.index_status = 'ready'
                AND v.version > COALESCE((SELECT version FROM policy_versions WHERE id = OLD.active_version_id), 0)))
        BEGIN SELECT RAISE(ABORT, 'active policy version must advance'); END""")
    for table in ("policy_chunks", "policy_requirements"):
        op.execute(f"""CREATE TRIGGER {table}_sealed BEFORE INSERT ON {table}
            WHEN EXISTS (SELECT 1 FROM policy_versions v JOIN policy_documents d ON d.id = v.document_id
                JOIN policy_versions active ON active.id = d.active_version_id
                WHERE v.id = NEW.policy_version_id AND active.version >= v.version)
                OR EXISTS (SELECT 1 FROM run_policies WHERE policy_version_id = NEW.policy_version_id)
            BEGIN SELECT RAISE(ABORT, 'published policy index is sealed'); END""")
        op.execute(f"""CREATE TRIGGER {table}_exact_source BEFORE INSERT ON {table}
            WHEN NOT EXISTS (SELECT 1 FROM policy_versions v WHERE v.id = NEW.policy_version_id
                AND NEW.source_end <= length(v.source_text)
                AND NEW.quote = substr(v.source_text, NEW.source_start + 1, NEW.source_end - NEW.source_start))
            BEGIN SELECT RAISE(ABORT, 'policy passage must match source'); END""")
    op.execute("""CREATE TRIGGER policy_chunks_source_hash BEFORE INSERT ON policy_chunks
        WHEN NEW.source_text_sha256 IS NOT (SELECT text_sha256 FROM policy_versions WHERE id = NEW.policy_version_id)
        BEGIN SELECT RAISE(ABORT, 'policy source hash mismatch'); END""")
    op.execute("""CREATE TRIGGER policy_requirements_exact_chunk BEFORE INSERT ON policy_requirements
        WHEN NOT EXISTS (SELECT 1 FROM policy_chunks c WHERE c.id = NEW.chunk_id
            AND c.policy_version_id = NEW.policy_version_id AND c.quote = NEW.quote
            AND c.source_start = NEW.source_start AND c.source_end = NEW.source_end)
        BEGIN SELECT RAISE(ABORT, 'requirement must match its chunk'); END""")
    op.execute("""CREATE TRIGGER run_policies_enqueue_only BEFORE INSERT ON run_policies
        WHEN EXISTS (SELECT 1 FROM run_policy_snapshots WHERE run_id = NEW.run_id)
            OR NOT EXISTS (SELECT 1 FROM extraction_runs WHERE id = NEW.run_id AND status = 'queued')
            OR NOT EXISTS (SELECT 1 FROM policy_documents WHERE id = NEW.policy_document_id
                           AND active_version_id = NEW.policy_version_id)
        BEGIN SELECT RAISE(ABORT, 'policy snapshot is sealed or not enqueue-time active'); END""")
    op.execute("""CREATE TRIGGER run_policy_snapshots_complete BEFORE INSERT ON run_policy_snapshots
        WHEN NOT EXISTS (SELECT 1 FROM extraction_runs WHERE id = NEW.run_id AND status = 'queued')
            OR NEW.version_count != (SELECT count(*) FROM run_policies WHERE run_id = NEW.run_id)
            OR NEW.version_count != (SELECT count(*) FROM policy_documents WHERE active_version_id IS NOT NULL)
        BEGIN SELECT RAISE(ABORT, 'policy snapshot must pin the full active set at enqueue'); END""")


def downgrade():
    # Refuse before any DDL: immutable snapshots must not be discarded on downgrade.
    connection = op.get_bind()
    for table in ("policy_documents", "policy_versions", "run_policy_snapshots", "run_policies"):
        if connection.scalar(sa.text(f"SELECT count(*) FROM {table}")):
            raise RuntimeError("Cannot downgrade a populated immutable policy store.")
    for table in ("run_policies", "run_policy_snapshots", "policy_requirements", "policy_chunks"):
        op.drop_table(table)
    op.drop_table("policy_documents")
    op.drop_table("policy_versions")
