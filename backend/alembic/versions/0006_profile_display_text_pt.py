"""Add the translated profile summary column."""

from alembic import op
import sqlalchemy as sa


revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("user_profiles", sa.Column("display_text_pt", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("user_profiles", "display_text_pt")
