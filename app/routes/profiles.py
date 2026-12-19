
import logging

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.dependencies import get_authenticated_user_id, get_current_user
from app.models import (
    Board,
    Pictogram,
    Profile,
    User,
)
from app.schemas.profile import (
    ProfileCreate,
    ProfileUpdate,
    ProfileResponse,
)
from app.services.pictogram_storage import (
    delete_custom_pictogram_image,
    validate_custom_pictogram_delete_path,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/profiles", tags=["Profiles"])

PROFILE_CREATE_MAX_ATTEMPTS = 3
RETRYABLE_POSTGRES_SQLSTATES = frozenset({"40001", "40P01"})


def _postgres_sqlstate(error: DBAPIError) -> str | None:
    """Return a PostgreSQL SQLSTATE exposed by the DBAPI exception chain."""
    pending = [error, error.orig]
    seen: set[int] = set()

    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))

        for attribute in ("sqlstate", "pgcode"):
            value = getattr(current, attribute, None)
            if isinstance(value, str):
                return value

        diagnostic = getattr(current, "diag", None)
        value = getattr(diagnostic, "sqlstate", None)
        if isinstance(value, str):
            return value

        pending.extend(
            item
            for item in (
                getattr(current, "orig", None),
                getattr(current, "__cause__", None),
                getattr(current, "__context__", None),
            )
            if item is not None
        )

    return None


@router.post(
    "/",
    response_model=ProfileResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_profile(
    profile_data: ProfileCreate,
    db: Session = Depends(get_db),
    authenticated_user_id: int = Depends(get_authenticated_user_id),
):
    profile = None

    for attempt in range(PROFILE_CREATE_MAX_ATTEMPTS):
        if db.in_transaction():
            raise RuntimeError(
                "A sessão de criação de perfil já possui uma transação ativa."
            )

        try:
            transaction = db.begin()
            existing_user_id = db.execute(
                update(User)
                .where(User.id == authenticated_user_id)
                .values(
                    profile_creation_version=(
                        User.profile_creation_version + 1
                    )
                )
                .returning(User.id)
            ).scalar_one_or_none()

            if existing_user_id is None:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Token inválido ou expirado.",
                )

            profile_count = db.execute(
                select(func.count(Profile.id)).where(
                    Profile.user_id == existing_user_id,
                )
            ).scalar_one()

            if profile_count >= 5:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Você atingiu o limite máximo de 5 perfis.",
                )

            profile = Profile(
                user_id=existing_user_id,
                name=profile_data.name,
            )
            db.add(profile)
            db.flush()
            transaction.commit()
        except HTTPException:
            db.rollback()
            raise
        except DBAPIError as error:
            try:
                # Finish rollback before starting a fresh transaction.
                db.rollback()
            except Exception:
                # If rollback itself fails, do not risk replaying this attempt.
                raise error
            retryable = _postgres_sqlstate(error) in RETRYABLE_POSTGRES_SQLSTATES
            if retryable and attempt + 1 < PROFILE_CREATE_MAX_ATTEMPTS:
                continue
            raise
        except Exception:
            db.rollback()
            raise

        # Commit succeeded. No operation after this point is retried.
        break

    if profile is None:
        raise RuntimeError("A criação de perfil terminou sem resultado.")

    db.refresh(profile)

    return profile


@router.get("/", response_model=list[ProfileResponse])
def get_profiles(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = db.execute(
        select(Profile)
        .where(Profile.user_id == current_user.id)
        .order_by(Profile.id)
    )

    return result.scalars().all()


@router.get("/{profile_id}", response_model=ProfileResponse)
def get_profile(
    profile_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = db.execute(
        select(Profile).where(
            Profile.id == profile_id,
            Profile.user_id == current_user.id,
        )
    )

    profile = result.scalar_one_or_none()

    if profile is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Perfil não encontrado.",
        )

    return profile


@router.put("/{profile_id}", response_model=ProfileResponse)
def update_profile(
    profile_id: int,
    profile_data: ProfileUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = db.execute(
        select(Profile).where(
            Profile.id == profile_id,
            Profile.user_id == current_user.id,
        )
    )

    profile = result.scalar_one_or_none()

    if profile is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Perfil não encontrado.",
        )

    profile.name = profile_data.name

    db.commit()
    db.refresh(profile)

    return profile


@router.delete(
    "/{profile_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_profile(
    profile_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # 1. Verifica se o perfil pertence ao usuario.
    profile = db.execute(
        select(Profile)
        .where(
            Profile.id == profile_id,
            Profile.user_id == current_user.id,
        )
        .with_for_update()
    ).scalar_one_or_none()

    if profile is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Perfil nao encontrado.",
        )

    board_id = db.execute(
        select(Board.id)
        .where(Board.profile_id == profile_id)
        .limit(1)
    ).scalar_one_or_none()

    if board_id is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Não é possível excluir o perfil enquanto ele possuir pranchas.",
        )

    # 2. Guarda os caminhos das imagens personalizadas.
    storage_paths = db.execute(
        select(Pictogram.storage_path).where(
            Pictogram.profile_id == profile_id,
            Pictogram.storage_path.is_not(None),
        )
    ).scalars().all()

    # Validate every stored object path before deleting database records.
    for storage_path in storage_paths:
        try:
            validate_custom_pictogram_delete_path(storage_path, profile_id)
        except ValueError as error:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="O caminho da imagem no Storage é inválido ou não pertence ao perfil.",
            ) from error

    try:
        # Remove somente os pictogramas personalizados.
        db.execute(
            delete(Pictogram).where(
                Pictogram.profile_id == profile_id,
            )
        )

        # A FK de boards.profile_id impede excluir o perfil se uma prancha
        # for criada depois da verificação acima.
        db.delete(profile)

        db.commit()

    except IntegrityError as error:
        db.rollback()

        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Nao foi possivel excluir o perfil devido a registros relacionados.",
        ) from error

    except Exception:
        db.rollback()
        raise

    # 8. Remove as imagens do Supabase.
    for storage_path in storage_paths:
        profile_prefix = f"{profile_id}/"
        if (
            not storage_path.startswith(profile_prefix)
            or "/" in storage_path[len(profile_prefix):]
            or "\\" in storage_path
        ):
            logger.error(
                "Profile %s was deleted, but skipped custom pictogram path "
                "that does not belong to it; orphan candidate path=%s",
                profile_id,
                storage_path,
            )
            continue

        try:
            delete_custom_pictogram_image(storage_path, profile_id)
        except Exception:
            logger.exception(
                "Profile %s was deleted, but its custom pictogram Storage "
                "object could not be removed; orphan candidate path=%s",
                profile_id,
                storage_path,
            )

    return None
