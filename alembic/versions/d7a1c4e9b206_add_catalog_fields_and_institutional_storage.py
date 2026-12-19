"""add catalog fields and institutional storage image source

Revision ID: d7a1c4e9b206
Revises: 6f3a9c2d8b41
Create Date: 2026-11-26
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "d7a1c4e9b206"
down_revision: Union[str, Sequence[str], None] = "6f3a9c2d8b41"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


IMAGE_SOURCE_CHECK = (
    "(profile_id IS NULL AND image_url IS NOT NULL "
    "AND storage_path IS NULL AND content_hash IS NULL) OR "
    "(profile_id IS NULL AND image_url IS NULL "
    "AND storage_path IS NOT NULL AND content_hash IS NULL) OR "
    "(profile_id IS NOT NULL AND image_url IS NULL "
    "AND storage_path IS NOT NULL)"
)

PREVIOUS_IMAGE_SOURCE_CHECK = (
    "(profile_id IS NULL AND image_url IS NOT NULL "
    "AND storage_path IS NULL AND content_hash IS NULL) OR "
    "(profile_id IS NOT NULL AND image_url IS NULL "
    "AND storage_path IS NOT NULL)"
)


def upgrade() -> None:
    """Add catalog metadata and allow institutional storage paths."""
    op.add_column(
        "categories",
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.true(),
            nullable=False,
        ),
    )
    op.add_column(
        "categories",
        sa.Column("catalog_key", sa.String(length=100), nullable=True),
    )
    op.create_unique_constraint(
        "uq_categories_catalog_key",
        "categories",
        ["catalog_key"],
    )
    op.create_check_constraint(
        "ck_categories_catalog_key_nonempty",
        "categories",
        "catalog_key IS NULL OR length(trim(catalog_key)) > 0",
    )

    op.add_column(
        "pictograms",
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.true(),
            nullable=False,
        ),
    )
    op.add_column(
        "pictograms",
        sa.Column("catalog_key", sa.String(length=100), nullable=True),
    )

    op.drop_constraint(
        "ck_pictograms_image_source_by_owner",
        "pictograms",
        type_="check",
    )
    op.create_check_constraint(
        "ck_pictograms_image_source_by_owner",
        "pictograms",
        IMAGE_SOURCE_CHECK,
    )
    op.create_check_constraint(
        "ck_pictograms_custom_catalog_key_null",
        "pictograms",
        "profile_id IS NULL OR catalog_key IS NULL",
    )
    op.create_check_constraint(
        "ck_pictograms_catalog_key_nonempty",
        "pictograms",
        "catalog_key IS NULL OR length(trim(catalog_key)) > 0",
    )
    op.create_index(
        "uq_pictograms_institutional_catalog_key",
        "pictograms",
        ["catalog_key"],
        unique=True,
        postgresql_where=sa.text("profile_id IS NULL AND catalog_key IS NOT NULL"),
    )


def downgrade() -> None:
    """Remove catalog metadata only when doing so cannot lose information."""
    bind = op.get_bind()

    # Keep writes out while the preflights run and the columns are removed.
    # SHARE ROW EXCLUSIVE conflicts with write locks but still permits reads.
    bind.exec_driver_sql(
        "LOCK TABLE categories, pictograms IN SHARE ROW EXCLUSIVE MODE"
    )

    category_inactive_count = bind.execute(
        sa.text("SELECT count(*) FROM categories WHERE is_active IS FALSE")
    ).scalar_one()
    pictogram_inactive_count = bind.execute(
        sa.text("SELECT count(*) FROM pictograms WHERE is_active IS FALSE")
    ).scalar_one()
    category_key_count = bind.execute(
        sa.text("SELECT count(*) FROM categories WHERE catalog_key IS NOT NULL")
    ).scalar_one()
    pictogram_key_count = bind.execute(
        sa.text("SELECT count(*) FROM pictograms WHERE catalog_key IS NOT NULL")
    ).scalar_one()
    institutional_storage_only_count = bind.execute(
        sa.text(
            "SELECT count(*) FROM pictograms "
            "WHERE profile_id IS NULL AND image_url IS NULL "
            "AND storage_path IS NOT NULL"
        )
    ).scalar_one()

    if any(
        (
            category_inactive_count,
            pictogram_inactive_count,
            category_key_count,
            pictogram_key_count,
            institutional_storage_only_count,
        )
    ):
        raise RuntimeError(
            "Cannot downgrade d7a1c4e9b206 without losing catalog information "
            "or invalidating institutional image sources. No schema or data "
            "was changed. Counts: "
            f"inactive categories={category_inactive_count}, "
            f"inactive pictograms={pictogram_inactive_count}, "
            f"categories with catalog_key={category_key_count}, "
            f"pictograms with catalog_key={pictogram_key_count}, "
            "institutional storage-only pictograms="
            f"{institutional_storage_only_count}."
        )

    op.drop_index(
        "uq_pictograms_institutional_catalog_key",
        table_name="pictograms",
    )
    op.drop_constraint(
        "ck_pictograms_custom_catalog_key_null",
        "pictograms",
        type_="check",
    )
    op.drop_constraint(
        "ck_pictograms_catalog_key_nonempty",
        "pictograms",
        type_="check",
    )
    op.drop_constraint(
        "ck_pictograms_image_source_by_owner",
        "pictograms",
        type_="check",
    )
    op.create_check_constraint(
        "ck_pictograms_image_source_by_owner",
        "pictograms",
        PREVIOUS_IMAGE_SOURCE_CHECK,
    )
    op.drop_column("pictograms", "catalog_key")
    op.drop_column("pictograms", "is_active")

    op.drop_constraint(
        "uq_categories_catalog_key",
        "categories",
        type_="unique",
    )
    op.drop_constraint(
        "ck_categories_catalog_key_nonempty",
        "categories",
        type_="check",
    )
    op.drop_column("categories", "catalog_key")
    op.drop_column("categories", "is_active")
