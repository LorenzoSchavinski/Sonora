"""Conversations gain a title and a last-activity stamp and lose is_active; a
message links to the proposal it announced and a proposal to its conversation.
Recreated table, dev db is disposable."""

from alembic import op
import sqlalchemy as sa


revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # messages keys on conversations.id, which the new table keeps, so its
    # foreign key resolves again once it is back.
    op.drop_table("conversations")
    op.create_table(
        "conversations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=40), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["profile_id"], ["user_profiles.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_conversations_profile_id", "conversations", ["profile_id"], unique=False)

    # inline_references: SQLite has no ALTER ADD CONSTRAINT, so the reference
    # has to ride along in the ADD COLUMN.
    op.add_column(
        "messages",
        sa.Column(
            "proposal_id",
            sa.Integer(),
            sa.ForeignKey("profile_proposals.id"),
            nullable=True,
        ),
        inline_references=True,
    )
    op.add_column(
        "profile_proposals",
        sa.Column(
            "conversation_id",
            sa.Integer(),
            sa.ForeignKey("conversations.id"),
            nullable=True,
        ),
        inline_references=True,
    )


def downgrade() -> None:
    raise NotImplementedError("0009 is one-way; recreate the dev db instead")
