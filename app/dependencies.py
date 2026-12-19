import re

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.models import User
from app.core.security import decode_access_token



oauth2_scheme = OAuth2PasswordBearer(
    tokenUrl="/auth/login"
)


def _get_authenticated_user_id(token: str) -> int:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Token inválido ou expirado.",
    )

    try:
        payload = decode_access_token(token)
        subject = payload.get("sub")
        if not isinstance(subject, str) or re.fullmatch(
            r"[1-9][0-9]*",
            subject,
        ) is None:
            raise ValueError("O claim sub deve ser um ID decimal positivo.")
        return int(subject)
    except Exception as error:
        raise credentials_exception from error


def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
):
    user_id = _get_authenticated_user_id(token)

    user = (
        db.query(User)
        .filter(User.id == user_id)
        .first()
    )

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token inválido ou expirado.",
        )

    return user


def get_authenticated_user_id(
    token: str = Depends(oauth2_scheme),
) -> int:
    """Validate the existing access token without opening a database session."""
    return _get_authenticated_user_id(token)
