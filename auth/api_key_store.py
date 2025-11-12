import json
import secrets
import time
from datetime import datetime
from threading import Lock
from typing import Any, Dict, List

from pydantic import BaseModel

from abstracted.config import Config
from abstracted.logger import get_logger
from abstracted.db.abstract import AbstractDb, FilterCondition
from abstracted.models.application import (
    User,
    UserApiKey,
    UserApiKeyInput,
    UserApiKeyStatus,
    UserRoleType,
)

log = get_logger(__name__)


class APIKeyRecord(BaseModel):
    token_encrypted: str
    active: bool = True


class NewApiKeyRequest(BaseModel):
    user_id: str
    created_by: str


class ApiKeyStore:
    """
    Singleton class to manage API keys.
    This class is responsible for checking, adding, and invalidating API keys.
    It uses a cache to store API keys temporarily for quick access.
    """

    _instance = None
    _lock = Lock()
    _initialized = False

    # Added params *args, **kwargs incase of future needs for additional params
    def __new__(cls, *args, **kwargs):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super(ApiKeyStore, cls).__new__(cls)
        return cls._instance

    def __init__(self, db: AbstractDb):
        if not self.__class__._initialized:
            self.db = db
            ttl_env = Config.API_KEY_CACHE_TTL
            self.ttl = int(ttl_env)

            self._cache: Dict[str, Dict[str, Any]] = {}  # token -> expiration time
            self.__class__._initialized = True

    def generate_api_key(self, prefix: str = Config.API_KEY_PREFIX) -> str:
        """
        Generate a unique API key.
        The key consists of a random part and a timestamp part to ensure uniqueness.
        The random part is generated using a secure random token, and the timestamp part
        is the current time in milliseconds, converted to hexadecimal to reduce length.
        """
        random_part = secrets.token_urlsafe(12)
        timestamp_part = hex(int(time.time() * 1000))[2:]  # hex reduces length
        return prefix + f"{random_part}_{timestamp_part}"

    async def _check_for_key_match(self, token: str):
        """
        Check if the token matches any API key in the database.
        """
        return await self.db.get_user_api_key(token)

    async def _invalidate_api_key(self, token: str, initiator_id: str) -> bool:
        """
        Invalidate an API key by removing it from the database and cache.
        """
        # Invalidate the cache
        if token in self._cache:
            del self._cache[token]
        user_api_key = await self.db.get_user_api_key(token)
        if user_api_key:
            actions = (
                json.loads(user_api_key.actions)
                if isinstance(user_api_key.actions, str)
                else user_api_key.actions
            )
            now = datetime.now()
            updates = {
                "status": UserApiKeyStatus.INVALIDATED,
                "updated_at": now,
                "actions": actions.update(
                    {
                        "invalidated_by": initiator_id,
                        "invalidated": now.isoformat(),
                    }
                ),
            }
            # Invalidate the API key in the database
            updated_api_key = await self.db.update_user_api_key(
                api_key=token, updates=updates
            )
            if updated_api_key:
                log.info(f"API key invalidated successfully.")
                return True
            else:
                log.error(f"Failed to invalidate API key.")
                raise ValueError(f"Failed to invalidate API key.")
        else:
            log.error(f"API key {token} not found in the database.")
            raise ValueError(f"API key not found in the database.")

    async def _get_user_by_api_key(self, token: str) -> User:
        """
        Get user by API key.
        """
        user = await self.db.get_user_by_api_key(api_key=token)
        if user and isinstance(user, User):
            return user
        else:
            log.error("User not found for the given API key.")
            raise ValueError("User not found for the given API key.")

    async def _add_new_api_key(self, api_key_input: UserApiKeyInput):
        """
        Add a new API key to the database and cache.
        """
        new_api_key = await self.db.create_api_key(api_key_input)
        if not new_api_key:
            log.error("Failed to create new API key.")
            raise ValueError("Failed to create new API key.")
        return new_api_key

    def _refresh_cache(self):
        """
        Refresh the cache by removing expired tokens.
        """
        now = time.time()
        self._cache = {
            token: self._cache[token]
            for token in self._cache
            if self._cache[token].get("expiry", 0) > now
        }

    async def check(self, token: str, is_admin_check: bool = False) -> bool:
        """
        Check if the API key is valid and optionally check if the user is an admin.
        This method checks the cache first, and if the key is not found or expired,
        it queries the database.
        """
        self._refresh_cache()
        if not token:
            log.error("API key is empty.")
            raise ValueError("API key is empty.")
        if token in self._cache:
            if is_admin_check:
                result = self._cache[token].get("is_admin", False)
                return result
            return True

        try:
            api_key_record = await self._check_for_key_match(token)
            if api_key_record:
                api_user = await self._get_user_by_api_key(token=token)
                is_admin = api_user.role == UserRoleType.ADMIN
                self._cache[api_key_record.key] = {
                    "expiry": time.time() + self.ttl,
                    "is_admin": is_admin,
                }
                if is_admin_check:
                    return is_admin
                return True
        except Exception as e:
            log.error(f"Error checking API key: {e}")
        return False

    async def list_keys(
        self,
        limit: int | None = None,
        offset: int | None = 0,
        filters: list[FilterCondition] = [],
    ) -> tuple[List[UserApiKey], int]:
        """
        List API keys from the database with optional filters.
        """
        return await self.db.get_api_keys(limit=limit, offset=offset, filters=filters)

    async def add_new_api_key(self, api_key_request: NewApiKeyRequest):
        """
        Add a new API key to the database and cache.
        """
        api_key_input = UserApiKeyInput(
            **api_key_request.model_dump(),
            key=self.generate_api_key(),
            created_at=datetime.now(),
            updated_at=datetime.now(),
            status=UserApiKeyStatus.ACTIVE,
            actions={
                "created_by": api_key_request.created_by,
                "created_at": datetime.now().isoformat(),
            },
            last_used_at=None,
        )
        return await self._add_new_api_key(api_key_input)

    async def invalidate(self, token: str, initiator_id: str) -> bool:
        """
        Invalidate an API key by removing it from the database and cache.
        """
        return await self._invalidate_api_key(token=token, initiator_id=initiator_id)

    async def get_user_by_api_key(self, token: str) -> User:
        """
        Get user by API key.
        """
        return await self._get_user_by_api_key(token=token)

    async def get_or_create_test_api_key(self):
        """
        Get or create a test API key for testing purposes.
        This method checks if a test API key exists, and if not, it creates one.
        """
        return await self.db.get_or_create_test_api_key()
