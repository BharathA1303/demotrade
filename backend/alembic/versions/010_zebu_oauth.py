"""Zebu OAuth: connection tracking, renewal lease and sign-in attempts

Revision ID: 010_zebu_oauth
Revises: 009_clear_broker_credentials
Create Date: 2027-01-01 00:00:00.000000

Additive only. Legacy Zebu secrets are removed by tools/cleanup_legacy_zebu.py.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects.postgresql import UUID

revision = "010_zebu_oauth"
down_revision = "009_clear_broker_credentials"
branch_labels = None
depends_on = None

_COLUMNS = (
    sa.Column("auth_method", sa.String(20), nullable=True),
    sa.Column("connection_version", sa.Integer(), nullable=False, server_default="0"),
    sa.Column("refresh_lease_id", sa.String(36), nullable=True),
    sa.Column("refresh_lease_until", sa.DateTime(timezone=True), nullable=True),
)


def upgrade() -> None:
    # init_db() applies the same change at startup, so skip whatever already exists.
    insp = sa_inspect(op.get_bind())
    existing = {c["name"] for c in insp.get_columns("broker_accounts")}
    for column in _COLUMNS:
        if column.name not in existing:
            op.add_column("broker_accounts", column.copy())

    if not insp.has_table("broker_oauth_transactions"):
        op.create_table(
            "broker_oauth_transactions",
            sa.Column("id", UUID(as_uuid=True), primary_key=True),
            sa.Column(
                "user_id",
                UUID(as_uuid=True),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("broker", sa.String(32), nullable=False),
            sa.Column("state_hash", sa.String(64), nullable=False, unique=True),
            sa.Column("browser_hash", sa.String(64), nullable=False, unique=True),
            sa.Column("return_to", sa.String(20), nullable=False),
            sa.Column("connection_version", sa.Integer(), nullable=False),
            sa.Column("status", sa.String(24), nullable=False),
            sa.Column("code_enc", sa.Text(), nullable=True),
            sa.Column("result_enc", sa.Text(), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index(
            "ix_broker_oauth_transactions_user_id", "broker_oauth_transactions", ["user_id"]
        )
        op.create_index(
            "ix_broker_oauth_transactions_expires_at", "broker_oauth_transactions", ["expires_at"]
        )


def downgrade() -> None:
    op.drop_table("broker_oauth_transactions")
    for column in reversed(_COLUMNS):
        op.drop_column("broker_accounts", column.name)
