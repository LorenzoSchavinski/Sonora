"""Add the profile language column."""

from alembic import op
import sqlalchemy as sa


revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "user_profiles",
        sa.Column(
            "language",
            sa.String(length=5),
            server_default=sa.text("'en'"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("user_profiles", "language")
