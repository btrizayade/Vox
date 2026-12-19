
from datetime import datetime, timezone

from sqlalchemy import (
    CheckConstraint,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class Pictogram(Base):
    __tablename__ = "pictograms"

    __table_args__ = (
        CheckConstraint(
            "(profile_id IS NULL AND image_url IS NOT NULL "
            "AND storage_path IS NULL AND content_hash IS NULL) OR "
            "(profile_id IS NULL AND image_url IS NULL "
            "AND storage_path IS NOT NULL AND content_hash IS NULL) OR "
            "(profile_id IS NOT NULL AND image_url IS NULL "
            "AND storage_path IS NOT NULL)",
            name="ck_pictograms_image_source_by_owner",
        ),
        CheckConstraint(
            "profile_id IS NULL OR catalog_key IS NULL",
            name="ck_pictograms_custom_catalog_key_null",
        ),
        CheckConstraint(
            "catalog_key IS NULL OR length(trim(catalog_key)) > 0",
            name="ck_pictograms_catalog_key_nonempty",
        ),
        UniqueConstraint(
            "profile_id",
            "content_hash",
            name="uq_pictograms_profile_content_hash",
        ),
        Index(
            "uq_pictograms_institutional_catalog_key",
            "catalog_key",
            unique=True,
            postgresql_where=text("profile_id IS NULL AND catalog_key IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
    )

    name: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default=true(),
        nullable=False,
    )

    catalog_key: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    # URL externa dos pictogramas institucionais.
    # Sera nula para pictogramas personalizados.
    image_url: Mapped[str | None] = mapped_column(
        String(500),
        nullable=True,
    )

    # Caminho do arquivo no Supabase Storage.
    # Sera preenchido somente para pictogramas personalizados.
    storage_path: Mapped[str | None] = mapped_column(
        String(500),
        nullable=True,
    )

    # Hash SHA-256 do arquivo original para impedir duplicatas por perfil.
    content_hash: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )

    # NULL indica um pictograma institucional.
    # Um ID indica o perfil proprietario.
    profile_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "profiles.id",
            name="fk_pictograms_profile_id_profiles",
        ),
        nullable=True,
        index=True,
    )

    category_id: Mapped[int] = mapped_column(
        ForeignKey("categories.id"),
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        nullable=False,
    )
