"""Create the profile proposal record."""

from alembic import op
import sqlalchemy as sa


revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "profile_proposals",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("session_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column("values", sa.Text(), nullable=False),
        sa.Column("expected_version", sa.Integer(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        # Literals, not the model's constants: a migration is fixed, the model is
        # not. They match app.models.profile_proposal exactly.
        sa.CheckConstraint(
            "kind IN ('chat', 'edit', 'rewrite')",
            name="ck_profile_proposals_kind",
        ),
        sa.CheckConstraint(
            "status IN ('accepted', 'applied', 'pending', 'rejected', 'superseded')",
            name="ck_profile_proposals_status",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_profile_proposals_session_status",
        "profile_proposals",
        ["session_id", "status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_profile_proposals_session_status", table_name="profile_proposals")
    op.drop_table("profile_proposals")
