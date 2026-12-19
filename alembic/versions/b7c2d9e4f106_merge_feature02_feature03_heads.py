"""Merge Feature 02 catalog and Feature 03 profile migration heads.

Revision ID: b7c2d9e4f106
Revises: d7a1c4e9b206, a9b8c7d6e5f4
Create Date: 2026-12-17
"""

from typing import Sequence, Union

from alembic import op


revision: str = "b7c2d9e4f106"
down_revision: Union[str, Sequence[str], None] = (
    "d7a1c4e9b206",
    "a9b8c7d6e5f4",
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
