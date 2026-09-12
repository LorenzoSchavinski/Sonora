"""Add the proposal diff column and the feedback sentiment check."""

from alembic import op
import sqlalchemy as sa


revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("profile_proposals", sa.Column("diff", sa.Text(), nullable=True))
    # Literal, not the model's constant: a migration is fixed, the model is
    # not. It matches app.models.feedback exactly.
    with op.batch_alter_table("feedback") as batch_op:
        batch_op.create_check_constraint(
            "ck_feedback_sentiment",
            "sentiment IN ('negative', 'positive')",
        )


def downgrade() -> None:
    with op.batch_alter_table("feedback") as batch_op:
        batch_op.drop_constraint("ck_feedback_sentiment", type_="check")
    op.drop_column("profile_proposals", "diff")
