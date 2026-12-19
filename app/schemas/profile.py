
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _normalize_profile_name(value: object) -> object:
    if isinstance(value, str):
        normalized = value.strip()
        if not normalized:
            raise ValueError("O nome do perfil não pode ser vazio.")
        return normalized
    return value


class ProfileCreate(BaseModel):
    name: str = Field(max_length=255)

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, value: object) -> object:
        return _normalize_profile_name(value)


class ProfileUpdate(BaseModel):
    name: str = Field(max_length=255)

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, value: object) -> object:
        return _normalize_profile_name(value)


class ProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    name: str
    created_at: datetime
    updated_at: datetime
