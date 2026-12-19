import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.models import User
from app.models.category import Category
from app.models.pictogram import Pictogram
from app.schemas.pictogram import PictogramResponse
from app.dependencies import get_current_user
from app.services.pictogram_storage import (
    INSTITUTIONAL_BUCKET_NAME,
    resolve_pictogram_image,
)


logger = logging.getLogger(__name__)


router = APIRouter(
    prefix="/pictograms",
    tags=["Pictograms"],
)


@router.get("/", response_model=list[PictogramResponse])
def get_pictograms(
    category_id: int | None = Query(default=None, gt=0),
    search: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    statement = (
        select(
            Pictogram,
            Category.name.label("category_name"),
        )
        .join(Category, Pictogram.category_id == Category.id)
        .order_by(Pictogram.id)
        .where(
            Pictogram.profile_id.is_(None),
            Pictogram.is_active.is_(True),
            Category.is_active.is_(True),
        )
    )

    if category_id is not None:
        category = db.get(Category, category_id)
        if category is None or not category.is_active:
            raise HTTPException(
                status_code=404,
                detail="Categoria nao encontrada.",
            )

        statement = statement.where(
            Pictogram.category_id == category_id
        )

    if search is not None:
        search = search.strip()

    if search:
        statement = statement.where(
            Pictogram.name.ilike(f"%{search}%")
        )

    result = db.execute(statement.offset(offset).limit(limit))

    pictograms = []

    for pictogram, category_name in result.all():
        pictograms.append(
            build_pictogram_response(pictogram, category_name)
        )

    return pictograms

@router.get("/{pictogram_id}", response_model=PictogramResponse)
def get_pictogram(
    pictogram_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    statement = (
        select(
            Pictogram,
            Category.name.label("category_name"),
        )
        .join(Category, Pictogram.category_id == Category.id)
        .where(
            Pictogram.id == pictogram_id,
            Pictogram.profile_id.is_(None),
            Pictogram.is_active.is_(True),
            Category.is_active.is_(True),
        )
    )

    result = db.execute(statement)
    row = result.one_or_none()

    if row is None:
        raise HTTPException(
            status_code=404,
            detail="Pictograma nao encontrado.",
        )

    pictogram, category_name = row

    return build_pictogram_response(
        pictogram,
        category_name,
    )


def build_pictogram_response(
    pictogram: Pictogram,
    category_name: str,
) -> PictogramResponse:
    try:
        image_url = resolve_pictogram_image(
            image_url=pictogram.image_url,
            storage_path=pictogram.storage_path,
            bucket_name=INSTITUTIONAL_BUCKET_NAME,
            expected_profile_id=pictogram.profile_id,
        )
    except Exception as error:
        logger.exception(
            "Failed to resolve image for institutional pictogram %s",
            pictogram.id,
        )
        raise HTTPException(
            status_code=502,
            detail="Não foi possível acessar a imagem.",
        ) from error

    return PictogramResponse(
        id=pictogram.id,
        name=pictogram.name,
        image_url=image_url,
        category_id=pictogram.category_id,
        category_name=category_name,
        created_at=pictogram.created_at,
    )
