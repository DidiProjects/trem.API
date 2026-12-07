from datetime import datetime
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.entities.permission import PERMISSION_NAME_PATTERN

SERVICE_SLUG_PATTERN = PERMISSION_NAME_PATTERN


def _check_url(value: str | None) -> str | None:
    if value is None or value == "":
        return None
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("Endereço precisa começar com http:// ou https:// e ter um host")
    if parts.username or parts.password:
        raise ValueError("Endereço não pode levar usuário ou senha")
    if any(c.isspace() for c in value):
        raise ValueError("Endereço não pode ter espaços")
    return value


class HubServiceCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    slug: str = Field(
        pattern=SERVICE_SLUG_PATTERN, description="Vira a permissão hub:<slug>; não muda depois"
    )
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    url: str | None = Field(default=None, max_length=500, description="http(s)://host[:porta][/caminho]")
    enabled: bool = True

    @field_validator("url")
    @classmethod
    def check_url(cls, v: str | None) -> str | None:
        return _check_url(v)


class HubServiceUpdate(BaseModel):
    """Only the fields sent change; null clears description and url."""

    model_config = ConfigDict(str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    url: str | None = Field(default=None, max_length=500)
    enabled: bool | None = None

    @field_validator("url")
    @classmethod
    def check_url(cls, v: str | None) -> str | None:
        return _check_url(v)


class HubServiceOrder(BaseModel):
    slugs: list[str] = Field(description="Todos os serviços, na ordem do catálogo")


class HubServiceResponse(BaseModel):
    """What the catalog shows to an account allowed to open the service."""

    slug: str
    name: str
    description: str | None
    url: str
    logo_url: str | None = Field(description="Caminho na API; muda quando o logo muda")


class HubServiceAdminResponse(BaseModel):
    slug: str
    permission: str
    name: str
    description: str | None
    url: str | None
    enabled: bool
    position: int
    logo_url: str | None
    created_at: datetime
    updated_at: datetime
