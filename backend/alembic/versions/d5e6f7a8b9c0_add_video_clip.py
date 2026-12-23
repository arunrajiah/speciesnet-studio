"""add_video_clip

Revision ID: d5e6f7a8b9c0
Revises: c4d5e6f7a8b9
Create Date: 2026-12-21 14:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d5e6f7a8b9c0"
down_revision: str | Sequence[str] | None = "c4d5e6f7a8b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Link frames taken from a video clip back to the clip."""
    with op.batch_alter_table("item", schema=None) as batch_op:
        batch_op.add_column(sa.Column("clip_path", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("clip_time", sa.Float(), nullable=True))
        batch_op.create_index(batch_op.f("ix_item_clip_path"), ["clip_path"], unique=False)


def downgrade() -> None:
    """Remove the clip link from items."""
    with op.batch_alter_table("item", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_item_clip_path"))
        batch_op.drop_column("clip_time")
        batch_op.drop_column("clip_path")
