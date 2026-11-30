import json
import os
import re
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from app.models.category import Category
from app.models.pictogram import Pictogram
from app.services.pictogram_storage import build_institutional_storage_path


SEED_USE_DEV_DATABASE_ENV = "VOX_SEED_USE_DEV_DATABASE"
DEV_MODE_VALUES = {"1", "true", "yes"}
CATALOG_SYNC_LOCK_KEY = 0x564F58434154414C
CATALOG_MANIFEST_PATH = (
    Path(__file__).resolve().parent / "catalog" / "manifest.json"
)
_CATEGORY_KEY_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9_-]{0,38}[a-z0-9])?$")


class CatalogManifestConflictError(RuntimeError):
    """The manifest cannot be reconciled without an explicit legacy mapping."""


def validate_catalog_manifest(manifest: dict[str, Any]) -> None:
    """Validate every manifest entry and reference before database writes."""
    if not isinstance(manifest, dict) or manifest.get("version") != 1:
        raise ValueError("Versão inválida no manifesto do catálogo institucional.")

    categories = manifest.get("categories")
    pictograms = manifest.get("pictograms")
    if not isinstance(categories, list) or not isinstance(pictograms, list):
        raise ValueError(
            "O manifesto deve conter listas de categorias e pictogramas."
        )

    _validate_category_entries(categories)
    _validate_pictogram_entries(pictograms, categories)


def load_catalog_manifest() -> dict[str, Any]:
    """Load and validate the versioned institutional catalog manifest."""
    manifest = json.loads(CATALOG_MANIFEST_PATH.read_text(encoding="utf-8"))
    validate_catalog_manifest(manifest)
    return manifest


def _validate_category_entries(categories: list[dict[str, Any]]) -> None:
    catalog_keys: set[str] = set()
    names: set[str] = set()

    for category in categories:
        if not isinstance(category, dict):
            raise ValueError("Cada categoria do manifesto deve ser um objeto.")

        catalog_key = category.get("catalog_key")
        name = category.get("name")
        if (
            not isinstance(catalog_key, str)
            or not _CATEGORY_KEY_PATTERN.fullmatch(catalog_key)
        ):
            raise ValueError("O manifesto contém um catalog_key inválido.")
        if not isinstance(name, str) or not name.strip() or len(name) > 100:
            raise ValueError("O manifesto contém um nome de categoria inválido.")
        if catalog_key in catalog_keys:
            raise ValueError(
                f"catalog_key duplicada no manifesto: {catalog_key}."
            )
        if name in names:
            raise ValueError(f"Nome duplicado no manifesto: {name}.")

        catalog_keys.add(catalog_key)
        names.add(name)


def _validate_pictogram_entries(
    pictograms: list[dict[str, Any]],
    categories: list[dict[str, Any]],
) -> None:
    category_keys = {entry["catalog_key"] for entry in categories}
    catalog_keys: set[str] = set()
    category_names: set[tuple[str, str]] = set()
    allowed_fields = {"catalog_key", "name", "category_key"}

    for entry in pictograms:
        if not isinstance(entry, dict):
            raise ValueError("Cada pictograma do manifesto deve ser um objeto.")
        if set(entry) - allowed_fields:
            raise ValueError("O manifesto contém campos não suportados em pictograma.")

        catalog_key = entry.get("catalog_key")
        name = entry.get("name")
        category_key = entry.get("category_key")
        if not isinstance(catalog_key, str) or not catalog_key.strip():
            raise ValueError("O manifesto contém um catalog_key de pictograma inválido.")
        try:
            build_institutional_storage_path(catalog_key)
        except ValueError as error:
            raise ValueError(
                "O manifesto contém um catalog_key de pictograma inválido."
            ) from error
        if not isinstance(name, str) or not name.strip() or len(name) > 100:
            raise ValueError("O manifesto contém um nome de pictograma inválido.")
        if not isinstance(category_key, str) or category_key not in category_keys:
            raise ValueError(
                f"O pictograma '{catalog_key}' referencia uma category_key "
                "ausente do manifesto."
            )

        if catalog_key in catalog_keys:
            raise ValueError(
                f"catalog_key duplicada no manifesto: {catalog_key}."
            )
        name_key = (category_key, name)
        if name_key in category_names:
            raise ValueError(
                f"Nome duplicado na categoria '{category_key}': {name}."
            )

        catalog_keys.add(catalog_key)
        category_names.add(name_key)


def _plan_category_sync(db, categories):
    planned = []
    for entry in categories:
        category_by_key = db.execute(
            select(Category).where(Category.catalog_key == entry["catalog_key"])
        ).scalar_one_or_none()
        category_by_name = db.execute(
            select(Category).where(Category.name == entry["name"])
        ).scalar_one_or_none()

        if category_by_key is None and category_by_name is not None:
            raise CatalogManifestConflictError(
                f"A categoria do manifesto '{entry['name']}' (catalog_key="
                f"'{entry['catalog_key']}') conflita com o registro ID "
                f"{category_by_name.id}, cuja catalog_key é "
                f"{category_by_name.catalog_key!r}. Informe um mapeamento "
                "explícito por ID; a seed não associa registros pelo nome."
            )

        if (
            category_by_key is not None
            and category_by_name is not None
            and category_by_name.id != category_by_key.id
        ):
            raise CatalogManifestConflictError(
                f"A categoria com catalog_key '{entry['catalog_key']}' "
                f"conflita com o nome '{entry['name']}' usado pelo registro "
                f"ID {category_by_name.id}. Informe um mapeamento explícito "
                "por ID antes de sincronizar."
            )

        planned.append((entry, category_by_key))

    manifest_keys = {entry["catalog_key"] for entry, _ in planned}
    existing_catalog_categories = db.execute(
        select(Category).where(Category.catalog_key.is_not(None))
    ).scalars().all()
    categories_to_deactivate = [
        category
        for category in existing_catalog_categories
        if category.catalog_key not in manifest_keys
    ]
    return planned, categories_to_deactivate


def _plan_pictogram_sync(
    db,
    pictograms,
    category_plan,
):
    categories_by_key = {
        entry["catalog_key"]: category
        for entry, category in category_plan
    }
    institutional_pictograms = db.execute(
        select(Pictogram).where(Pictogram.profile_id.is_(None))
    ).scalars().all()

    pictograms_by_key = {}
    for pictogram in institutional_pictograms:
        if pictogram.catalog_key is None:
            continue
        if pictogram.catalog_key in pictograms_by_key:
            raise CatalogManifestConflictError(
                f"Mais de um pictograma institucional usa a catalog_key "
                f"'{pictogram.catalog_key}'."
            )
        pictograms_by_key[pictogram.catalog_key] = pictogram

    planned = []
    for entry in pictograms:
        category = categories_by_key[entry["category_key"]]
        if category is not None and not category.is_active:
            raise CatalogManifestConflictError(
                f"O pictograma '{entry['catalog_key']}' referencia a categoria "
                f"inativa '{entry['category_key']}'."
            )

        existing = pictograms_by_key.get(entry["catalog_key"])
        target_category_id = category.id if category is not None else None
        if target_category_id is not None:
            name_conflict = next(
                (
                    row
                    for row in institutional_pictograms
                    if row.id != getattr(existing, "id", None)
                    and row.category_id == target_category_id
                    and row.name == entry["name"]
                ),
                None,
            )
            if name_conflict is not None:
                raise CatalogManifestConflictError(
                    f"O nome '{entry['name']}' já está em uso na categoria "
                    f"'{entry['category_key']}' pelo pictograma ID "
                    f"{name_conflict.id}; a seed não associa registros "
                    "legados pelo nome."
                )

        if existing is None:
            raise RuntimeError(
                f"Não é possível criar o pictograma '{entry['catalog_key']}': "
                "a verificação confiável da disponibilidade da imagem ainda "
                "não está implementada."
            )

        planned.append((entry, existing, category))

    manifest_keys = {entry["catalog_key"] for entry in pictograms}
    pictograms_to_deactivate = [
        row
        for row in institutional_pictograms
        if row.catalog_key is not None and row.catalog_key not in manifest_keys
    ]
    return planned, pictograms_to_deactivate


def seed_catalog(
    db,
    manifest: dict[str, Any] | None = None,
    *,
    _sync_pictograms: bool = True,
) -> None:
    """Preflight and synchronize categories and institutional pictograms."""
    if manifest is None:
        manifest = load_catalog_manifest()
    else:
        validate_catalog_manifest(manifest)

    categories = manifest["categories"]
    pictograms = manifest["pictograms"]
    # The transaction-scoped lock protects both catalog plans and mutations.
    db.execute(
        text("SELECT pg_advisory_xact_lock(:lock_key)"),
        {"lock_key": CATALOG_SYNC_LOCK_KEY},
    )

    category_plan, categories_to_deactivate = _plan_category_sync(db, categories)
    if _sync_pictograms:
        pictogram_plan, pictograms_to_deactivate = _plan_pictogram_sync(
            db,
            pictograms,
            category_plan,
        )
    else:
        pictogram_plan, pictograms_to_deactivate = [], []

    # Apply category mutations only after the complete manifest and both plans
    # have passed validation and conflict checks.
    categories_by_key = {}
    for entry, category in category_plan:
        if category is None:
            category = Category(
                catalog_key=entry["catalog_key"],
                name=entry["name"],
                is_active=True,
            )
            db.add(category)
        else:
            category.name = entry["name"]
        categories_by_key[entry["catalog_key"]] = category

    for category in categories_to_deactivate:
        category.is_active = False

    db.flush()

    for entry, pictogram, _planned_category in pictogram_plan:
        category = categories_by_key[entry["category_key"]]
        pictogram.name = entry["name"]
        pictogram.category_id = category.id

    for pictogram in pictograms_to_deactivate:
        pictogram.is_active = False

    db.flush()


def seed_categories(db, categories: list[dict[str, str]] | None = None) -> None:
    """Backward-compatible category-only entry point used by existing tests."""
    if categories is None:
        seed_catalog(db)
        return

    seed_catalog(
        db,
        {"version": 1, "categories": categories, "pictograms": []},
        _sync_pictograms=False,
    )

def _get_session_factory():
    """Select the seed database without falling back from requested dev mode."""
    load_dotenv()
    use_dev_database = (
        os.getenv(SEED_USE_DEV_DATABASE_ENV, "").strip().lower()
        in DEV_MODE_VALUES
    )

    if use_dev_database:
        database_url = os.getenv("DATABASE_URL_DEV")
        if not database_url:
            raise RuntimeError(
                f"{SEED_USE_DEV_DATABASE_ENV} foi solicitado, mas "
                "DATABASE_URL_DEV não está definida. A seed foi interrompida "
                "sem fallback para DATABASE_URL."
            )

        engine_options: dict[str, Any] = {"pool_pre_ping": True}
        if database_url.startswith(
            ("postgresql://", "postgresql+psycopg2://")
        ):
            engine_options["connect_args"] = {"connect_timeout": 10}

        engine = create_engine(database_url, **engine_options)
        factory = sessionmaker(
            autocommit=False,
            autoflush=False,
            bind=engine,
        )
        return factory, engine

    # Preserve the existing application database selection outside seed dev mode.
    from app.database.connection import SessionLocal

    return SessionLocal, None


def seed() -> None:
    session_factory, owned_engine = _get_session_factory()
    db = None

    try:
        db = session_factory()
        seed_categories(db)
        db.commit()
    except Exception:
        if db is not None:
            db.rollback()
        raise
    finally:
        if db is not None:
            db.close()
        if owned_engine is not None:
            owned_engine.dispose()


if __name__ == "__main__":
    seed()
    print("Seed executado com sucesso.")
