from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.entities.permission import split_permission_key

CLIENT_NAME_PATTERN = r"^[a-zA-Z0-9_.-]+$"


class ApiClientCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(
        min_length=3,
        max_length=100,
        pattern=CLIENT_NAME_PATTERN,
        description="Identificador da aplicação, ex: flight-api",
    )
    permissions: list[str] = Field(
        min_length=1,
        description='Chaves "<aplicação>:<permissão>", ex: trem:ai',
    )
    description: str | None = Field(default=None, max_length=500)
    user_id: str | None = Field(
        default=None,
        description="Dono da chave. As permissões precisam estar entre as dele; sem dono, é chave de serviço",
    )

    @field_validator("permissions")
    @classmethod
    def validate_permissions(cls, v: list[str]) -> list[str]:
        for key in v:
            split_permission_key(key)
        return sorted(set(v))


class ApiClientResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    description: str | None
    permissions: list[str]
    user_id: str | None
    key_hint: str | None = None
    revoked: bool
    last_used_at: datetime | None
    created_at: datetime


class ApiClientCreatedResponse(ApiClientResponse):
    """
    Resposta da criação — único momento em que a chave existe em claro.

    O banco guarda só o hash; se a chave for perdida, revogue e crie outra.
    """

    api_key: str
    warning: str = "Guarde esta chave agora: ela não pode ser recuperada depois."


class OwnApiKeyCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(
        min_length=1, max_length=50, pattern=CLIENT_NAME_PATTERN, description="Ex: notebook, script-backup"
    )
    permissions: list[str] | None = Field(
        default=None, description="Subconjunto das suas permissões trem:*; ausente = todas elas"
    )
    description: str | None = Field(default=None, max_length=500)

    @field_validator("permissions")
    @classmethod
    def validate_permissions(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return v
        for key in v:
            split_permission_key(key)
        return sorted(set(v))


class OwnApiKeyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    description: str | None
    permissions: list[str]
    key_hint: str | None
    revoked: bool
    last_used_at: datetime | None
    created_at: datetime


class OwnApiKeyCreatedResponse(OwnApiKeyResponse):
    api_key: str
    warning: str = "Guarde esta chave agora: ela não pode ser vista de novo."


class MeResponse(BaseModel):
    id: str
    username: str
    email: str | None
    permissions: list[str]
    api_keys_active: int
    api_keys_limit: int
