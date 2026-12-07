
import logging

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.dependencies import get_current_user
from app.models import Board, BoardItem, Category, Pictogram, Profile, User
from app.schemas.board_item import (
    BoardItemCreate,
    BoardItemResponse,
    BoardItemsReorder,
)
from app.schemas.pictogram import PictogramResponse
from app.services.pictogram_storage import (
    CUSTOM_BUCKET_NAME,
    INSTITUTIONAL_BUCKET_NAME,
    resolve_pictogram_image,
)


router = APIRouter(
    prefix="/boards",
    tags=["Board Items"],
)

logger = logging.getLogger(__name__)


def get_accessible_board(
    db: Session,
    board_id: int,
    user_id: int,
):
    """Retorna uma prancha padrao ou personalizada acessivel ao usuario."""

    result = db.execute(
        select(Board)
        .outerjoin(Profile, Board.profile_id == Profile.id)
        .where(
            Board.id == board_id,
            or_(
                Board.board_type == "system",
                and_(
                    Board.board_type == "custom",
                    Profile.user_id == user_id,
                ),
            ),
        )
    )

    return result.scalar_one_or_none()


def get_editable_board(
    db: Session,
    board_id: int,
    user_id: int,
):
    """Retorna somente uma prancha personalizada do usuario."""

    result = db.execute(
        select(Board)
        .join(Profile, Board.profile_id == Profile.id)
        .where(
            Board.id == board_id,
            Board.board_type == "custom",
            Profile.user_id == user_id,
        )
    )

    return result.scalar_one_or_none()


def build_board_item_response(
    board_item: BoardItem,
    pictogram: Pictogram,
    category_name: str,
):
    """Monta a resposta com os dados do item e do pictograma."""

    bucket_name = (
        CUSTOM_BUCKET_NAME
        if pictogram.profile_id is not None
        else INSTITUTIONAL_BUCKET_NAME
    )

    try:
        image_url = resolve_pictogram_image(
            image_url=pictogram.image_url,
            storage_path=pictogram.storage_path,
            bucket_name=bucket_name,
            expected_profile_id=pictogram.profile_id,
        )
    except Exception as error:
        logger.exception(
            "Failed to resolve image for board pictogram %s",
            pictogram.id,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Não foi possível acessar a imagem.",
        ) from error

    return BoardItemResponse(
        id=board_item.id,
        board_id=board_item.board_id,
        pictogram_id=board_item.pictogram_id,
        position=board_item.position,
        pictogram=PictogramResponse(
            id=pictogram.id,
            name=pictogram.name,
            image_url=image_url,
            category_id=pictogram.category_id,
            category_name=category_name,
            created_at=pictogram.created_at,
        ),
    )


@router.post(
    "/{board_id}/items",
    response_model=BoardItemResponse,
    status_code=status.HTTP_201_CREATED,
)
def add_board_item(
    board_id: int,
    item_data: BoardItemCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # Verifica se a prancha pertence ao usuario e pode ser editada.
    board = get_editable_board(
        db,
        board_id,
        current_user.id,
    )

    if board is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Prancha personalizada nao encontrada.",
        )

    # Busca o pictograma e o nome da sua categoria.
    pictogram_result = db.execute(
        select(
            Pictogram,
            Category.name.label("category_name"),
            Category.is_active.label("category_is_active"),
        )
        .join(Category, Pictogram.category_id == Category.id)
        .where(Pictogram.id == item_data.pictogram_id)
    )

    pictogram_row = pictogram_result.one_or_none()

    if pictogram_row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Pictograma nao encontrado.",
        )

    pictogram, category_name, category_is_active = pictogram_row

    # Impede o uso de pictogramas de outro perfil.
    if (
        pictogram.profile_id is not None
        and pictogram.profile_id != board.profile_id
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Pictograma nao encontrado.",
        )

    # Categorias inativas não aceitam novas inclusões de nenhum tipo.
    # A flag do pictograma só se aplica aos registros institucionais.
    if not category_is_active or (
        pictogram.profile_id is None and not pictogram.is_active
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Pictograma nao encontrado.",
        )

    # Impede adicionar o mesmo pictograma duas vezes na prancha.
    existing_item = db.execute(
        select(BoardItem.id).where(
            BoardItem.board_id == board_id,
            BoardItem.pictogram_id == item_data.pictogram_id,
        )
    ).scalar_one_or_none()

    if existing_item is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Este pictograma ja esta na prancha.",
        )

    # Calcula a proxima posicao disponivel.
    max_position = db.execute(
        select(func.max(BoardItem.position)).where(
            BoardItem.board_id == board_id,
        )
    ).scalar_one()

    next_position = (max_position or 0) + 1

    board_item = BoardItem(
        board_id=board_id,
        pictogram_id=pictogram.id,
        position=next_position,
    )

    db.add(board_item)

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conflito ao adicionar pictograma. Atualize a prancha e tente novamente.",
        )

    db.refresh(board_item)

    return build_board_item_response(
        board_item,
        pictogram,
        category_name,
    )


@router.get(
    "/{board_id}/items",
    response_model=list[BoardItemResponse],
)
def get_board_items(
    board_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # Verifica se o usuario pode consultar a prancha.
    board = get_accessible_board(
        db,
        board_id,
        current_user.id,
    )

    if board is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Prancha nao encontrada.",
        )

    # Busca os itens e seus respectivos pictogramas.
    result = db.execute(
        select(
            BoardItem,
            Pictogram,
            Category.name.label("category_name"),
        )
        .join(
            Pictogram,
            BoardItem.pictogram_id == Pictogram.id,
        )
        .join(
            Category,
            Pictogram.category_id == Category.id,
        )
        .where(
            BoardItem.board_id == board_id,
            or_(
                Pictogram.profile_id.is_(None),
                Pictogram.profile_id == board.profile_id,
            ),
        )
        .order_by(BoardItem.position)
    )

    rows = result.all()

    return [
        build_board_item_response(
            board_item,
            pictogram,
            category_name,
        )
        for board_item, pictogram, category_name in rows
    ]

@router.delete(
    "/{board_id}/items/{item_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def remove_board_item(
    board_id: int,
    item_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    board = get_editable_board(db, board_id, current_user.id)

    if board is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Prancha personalizada nao encontrada.",
        )

    board_item = db.execute(
        select(BoardItem).where(
            BoardItem.id == item_id,
            BoardItem.board_id == board_id,
        )
    ).scalar_one_or_none()

    if board_item is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Item nao encontrado nesta prancha.",
        )

    try:
        # Remove somente a associacao entre a prancha e o pictograma.
        # O pictograma continua existindo no catalogo.
        db.delete(board_item)
        db.flush()

        # Busca os itens restantes na ordem atual.
        remaining_items = db.execute(
            select(BoardItem)
            .where(BoardItem.board_id == board_id)
            .order_by(BoardItem.position)
        ).scalars().all()

        if remaining_items:
            # Etapa 1: move as posicoes para uma faixa temporaria,
            # evitando conflitos com a restricao de unicidade.
            max_position = max(
                item.position for item in remaining_items
            )
            offset = max_position + len(remaining_items) + 1

            for item in remaining_items:
                item.position += offset

            db.flush()

            # Etapa 2: atribui novamente as posicoes sequenciais.
            for new_position, item in enumerate(
                remaining_items,
                start=1,
            ):
                item.position = new_position

        db.commit()

    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conflito ao remover o item. Atualize a prancha e tente novamente.",
        )

    return None

@router.patch(
    "/{board_id}/items/reorder",
    response_model=list[BoardItemResponse],
)
def reorder_board_items(
    board_id: int,
    reorder_data: BoardItemsReorder,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    board = get_editable_board(db, board_id, current_user.id)

    if board is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Prancha personalizada nao encontrada.",
        )

    # Busca todos os itens pertencentes a prancha.
    board_items = db.execute(
        select(BoardItem)
        .join(
            Pictogram,
            BoardItem.pictogram_id == Pictogram.id,
        )
        .where(
            BoardItem.board_id == board_id,
            or_(
                Pictogram.profile_id.is_(None),
                Pictogram.profile_id == board.profile_id,
            ),
        )
    ).scalars().all()

    items_by_id = {
        item.id: item
        for item in board_items
    }

    existing_ids = set(items_by_id.keys())
    requested_ids = reorder_data.item_ids

    # A lista precisa conter todos os itens da prancha.
    if (
        len(requested_ids) != len(existing_ids)
        or set(requested_ids) != existing_ids
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="A lista nao pode conter IDs duplicados.",
        )

    try:
        # Calcula uma faixa temporaria de posicoes.
        max_position = max(
            item.position for item in board_items
        )

        offset = max_position + len(board_items) + 1

        # Primeira etapa: move os itens para posicoes temporarias.
        # Isso evita conflitos com a restricao de unicidade.
        for item in board_items:
            item.position += offset

        db.flush()

        # Segunda etapa: aplica a nova ordem solicitada.
        for new_position, item_id in enumerate(
            requested_ids,
            start=1,
        ):
            items_by_id[item_id].position = new_position

        db.commit()

    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conflito ao reorganizar os itens. Atualize a prancha e tente novamente.",
        )

    # Recupera os itens na nova ordem, incluindo os dados dos pictogramas.
    result = db.execute(
        select(
            BoardItem,
            Pictogram,
            Category.name.label("category_name"),
        )
        .join(Pictogram, BoardItem.pictogram_id == Pictogram.id)
        .join(Category, Pictogram.category_id == Category.id)
        .where(
            BoardItem.board_id == board_id,
            or_(
                Pictogram.profile_id.is_(None),
                Pictogram.profile_id == board.profile_id,
            ),
        )
        .order_by(BoardItem.position)
    )

    rows = result.all()

    return [
        build_board_item_response(
            board_item,
            pictogram,
            category_name,
        )
        for board_item, pictogram, category_name in rows
    ]
