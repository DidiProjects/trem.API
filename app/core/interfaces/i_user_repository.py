from abc import ABC, abstractmethod

from app.domain.entities.user import User


class IUserRepository(ABC):
    @abstractmethod
    async def get_by_id(self, user_id: str) -> User | None: ...

    @abstractmethod
    async def get_by_username(self, username: str) -> User | None: ...

    @abstractmethod
    async def get_by_email(self, email: str) -> User | None: ...

    @abstractmethod
    async def create(self, username: str, email: str | None = None) -> User: ...

    @abstractmethod
    async def replace_permissions(
        self, user_id: str, permission_ids: list, granted_by: str | None
    ) -> None: ...
