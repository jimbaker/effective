"""root_scope: the governance a queue holds over every run it admits, and its history

Append-only, like the ledger: the newest revision of a queue is in force, and each task the
engine inserts carries the one in force at its insert (`effective.ops.ROOT_PARAM`).

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "root_scope",
        sa.Column("queue", sa.String(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("governance", JSONB(), nullable=False),
        sa.Column("set_by", sa.String(), nullable=False),
        sa.Column(
            "set_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("queue", "revision"),
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION root_scope_append_only() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'root_scope is append-only (% blocked)', TG_OP;
        END;
        $$;
        """
    )
    op.execute(
        "CREATE TRIGGER root_scope_no_mutate BEFORE UPDATE OR DELETE ON root_scope "
        "FOR EACH ROW EXECUTE FUNCTION root_scope_append_only();"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS root_scope_no_mutate ON root_scope;")
    op.drop_table("root_scope")
    op.execute("DROP FUNCTION IF EXISTS root_scope_append_only();")
