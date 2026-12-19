"""merge pictogram migration heads

Revision ID: 6f3a9c2d8b41
Revises: 49c7a4d210ef, 91da7eb25d4f
Create Date: 2026-11-26
"""

from typing import Sequence, Union


# revision identifiers, used by Alembic.
revision: str = "6f3a9c2d8b41"
down_revision: Union[str, Sequence[str], None] = (
    "49c7a4d210ef",
    "91da7eb25d4f",
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Merge the pictogram migration heads."""
    pass


def downgrade() -> None:
    """Remove the merge revision without changing the schema."""
    pass
