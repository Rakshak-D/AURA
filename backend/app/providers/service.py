"""Authenticated service boundary for the two A1-G provider adapters."""

from __future__ import annotations

import asyncio
import ipaddress
import time
from urllib.parse import urlsplit
from uuid import uuid4

from sqlalchemy.exc import IntegrityError

from ..config import config
from ..database import utc_now
from ..exposure import is_this_computer
from ..models.sql_models import (
    ModelRoleSelection,
    ProviderCapabilityCache,
    ProviderConnection,
    ProviderCredential,
    UserModelPreference,
)
from .contracts import (
    CapabilityEvidenceSource,
    CapabilityState,
    ModelRole,
    ProviderConnectionContext,
    ProviderId,
)
from .errors import ProviderError, ProviderErrorCode, normalize_provider_error
from .endpoint_policy import EndpointPolicy, _parse_endpoint
from .ollama import OllamaAdapter
from .openai_compatible import OpenAICompatibleAdapter
from .secret_store import SecretStore, build_production_secret_store
from .transport import ProviderTransport, TransportLimits

FUNCTIONAL_PROVIDER_TYPES = (ProviderId.OLLAMA, ProviderId.OPENAI_COMPATIBLE)
_CAPABILITY_FIELDS = (
    "tools",
    "json_mode",
    "vision",
    "streaming",
    "embeddings",
)
_INVALID_ENDPOINT_MESSAGE = (
    "Enter a valid provider URL without embedded credentials, query parameters, or fragments."
)


def _configured_endpoint(url: str):
    """Validate a stored endpoint without resolving DNS or exposing input text."""
    try:
        return _parse_endpoint(url, allow_query=False)
    except ProviderError:
        raise ValueError(_INVALID_ENDPOINT_MESSAGE) from None


def _safe_identifier(value: str, *, maximum: int = 512) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > maximum
        or any(ord(character) < 32 or ord(character) == 127 for character in value)
    ):
        raise ProviderError(ProviderErrorCode.INCOMPLETE_CONFIGURATION)
    return value


def _public_locality(connection: ProviderConnection) -> str:
    """Return the configured source class without consulting client input."""
    if connection.provider_type == ProviderId.OLLAMA.value and connection.base_url != config.ollama_url:
        return "local"
    if connection.provider_type == ProviderId.OLLAMA.value:
        # The host of a container is still this computer; any other address is not.
        named = (urlsplit(config.ollama_url).hostname or "") in ("localhost", "host.docker.internal")
        return "local" if named or is_this_computer(urlsplit(config.ollama_url).hostname) else "network"
    try:
        host = (connection.base_url or "").split("://", 1)[1].split("/", 1)[0]
        host = host.rsplit("@", 1)[-1]
        if host.startswith("["):
            host = host[1:].split("]", 1)[0]
        else:
            host = host.split(":", 1)[0]
        if host == "localhost" or ipaddress.ip_address(host).is_loopback:
            return "local"
    except (ValueError, IndexError):
        pass
    return "cloud"


class ProviderService:
    """Owner-scoped connection operations using accepted A1 adapters only."""

    def __init__(
        self,
        *,
        transport: ProviderTransport | None = None,
        secret_store: SecretStore | None = None,
    ) -> None:
        # A cold local model can take a minute to produce its first token on a
        # laptop, so allow far longer silences than a hosted API would need.
        self.transport = transport or ProviderTransport(
            endpoint_policy=EndpointPolicy(ollama_endpoint=config.ollama_url),
            limits=TransportLimits(read_timeout=180.0, max_stream_duration=600.0),
        )
        self.secret_store = secret_store or build_production_secret_store()

    @staticmethod
    def _owned_connection(session, user_id: int, connection_id: str) -> ProviderConnection:
        connection = ProviderConnection.get_owned(session, user_id, connection_id)
        if connection is None:
            raise LookupError("provider connection not found")
        if connection.deleted_at is not None:
            raise ProviderError(ProviderErrorCode.CONNECTION_REMOVED)
        if connection.provider_type not in {item.value for item in FUNCTIONAL_PROVIDER_TYPES}:
            raise ProviderError(ProviderErrorCode.UNSUPPORTED_CAPABILITY)
        return connection

    @staticmethod
    def _connection_value(connection: ProviderConnection, session) -> dict[str, object]:
        credential = ProviderCredential.get_owned(
            session, connection.user_id, connection.id
        )
        token_parameter = (connection.configuration or {}).get(
            "token_limit_parameter", "max_tokens"
        )
        if token_parameter not in {"max_tokens", "max_completion_tokens"}:
            token_parameter = "max_tokens"
        return {
            "id": connection.id,
            "name": connection.name,
            "provider_type": connection.provider_type,
            "base_url": connection.base_url,
            "removed": connection.deleted_at is not None,
            "has_api_key": credential is not None,
            "token_limit_parameter": token_parameter,
        }

    def snapshot(self, session, user_id: int) -> dict[str, object]:
        connections = (
            session.query(ProviderConnection)
            .filter_by(user_id=user_id, deleted_at=None)
            .order_by(ProviderConnection.created_at, ProviderConnection.name)
            .all()
        )
        selections = {
            role: ModelRoleSelection.get_for_user(session, user_id, role)
            for role in (item.value for item in ModelRole)
        }
        role_values: dict[str, object] = {}
        for role, selection in selections.items():
            if selection is None:
                role_values[role] = None
                continue
            connection = selection.connection
            role_values[role] = {
                "connection_id": selection.connection_id,
                "connection_name": connection.name if connection is not None else "Unavailable connection",
                "provider_type": connection.provider_type if connection is not None else None,
                "model_id": selection.model_id,
                "available": bool(connection is not None and connection.deleted_at is None),
                "unavailable_reason": (
                    "connection_removed"
                    if connection is not None and connection.deleted_at is not None
                    else None
                ),
            }

        chat = selections[ModelRole.CHAT.value]
        router = selections[ModelRole.ROUTER.value]
        embedding = selections[ModelRole.EMBEDDING.value]
        resolved_roles: dict[str, object] = {
            "chat": role_values[ModelRole.CHAT.value],
            "router": role_values[ModelRole.ROUTER.value]
            if router is not None
            else ({**role_values[ModelRole.CHAT.value], "fallback": True} if chat and role_values[ModelRole.CHAT.value]["available"] else None),
            "embedding": role_values[ModelRole.EMBEDDING.value],
        }
        if embedding is None and chat is not None and role_values[ModelRole.CHAT.value]["available"]:
            chat_connection = chat.connection
            if chat_connection is not None:
                cache = chat_connection.current_capability_cache(session, chat.model_id)
                if (
                    cache is not None
                    and cache.embeddings == CapabilityState.SUPPORTED.value
                    and cache.embeddings_source
                    in {
                        CapabilityEvidenceSource.CONTROLLED_PROBE.value,
                        CapabilityEvidenceSource.PROVIDER_METADATA.value,
                    }
                ):
                    resolved_roles["embedding"] = {
                        **role_values[ModelRole.CHAT.value],
                        "fallback": True,
                    }

        preference = UserModelPreference.get_or_default(session, user_id)
        return {
            "local_only": bool(preference.local_only),
            "connections": [self._connection_value(connection, session) for connection in connections],
            "roles": role_values,
            "resolved_roles": resolved_roles,
            "provider_types": [
                {"id": item.value, "name": "Ollama" if item is ProviderId.OLLAMA else "OpenAI-compatible"}
                for item in FUNCTIONAL_PROVIDER_TYPES
            ],
        }

    def create_connection(
        self,
        session,
        user_id: int,
        *,
        name: str,
        provider_type: str,
        base_url: str | None = None,
        token_limit_parameter: str = "max_tokens",
    ) -> dict[str, object]:
        try:
            provider = ProviderId(provider_type)
        except (TypeError, ValueError):
            raise ProviderError(ProviderErrorCode.UNSUPPORTED_CAPABILITY) from None
        if provider not in FUNCTIONAL_PROVIDER_TYPES:
            raise ProviderError(ProviderErrorCode.UNSUPPORTED_CAPABILITY)
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 100:
            raise ProviderError(ProviderErrorCode.INCOMPLETE_CONFIGURATION)
        if token_limit_parameter not in {"max_tokens", "max_completion_tokens"}:
            raise ProviderError(ProviderErrorCode.INCOMPLETE_CONFIGURATION)
        if provider is ProviderId.OLLAMA:
            base_url = base_url or config.ollama_url
        if not isinstance(base_url, str) or not base_url.strip() or len(base_url) > 2048:
            raise ProviderError(ProviderErrorCode.INCOMPLETE_CONFIGURATION)
        base_url = base_url.strip()
        _configured_endpoint(base_url)
        connection = ProviderConnection(
            id=str(uuid4()),
            user_id=user_id,
            name=name.strip(),
            provider_type=provider.value,
            base_url=base_url,
            configuration={"token_limit_parameter": token_limit_parameter},
        )
        session.add(connection)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            raise ValueError("A connection with that name already exists.") from None
        session.refresh(connection)
        return self._connection_value(connection, session)

    def update_connection(
        self,
        session,
        user_id: int,
        connection_id: str,
        *,
        name: str | None = None,
        base_url: str | None = None,
        token_limit_parameter: str | None = None,
    ) -> dict[str, object]:
        connection = self._owned_connection(session, user_id, connection_id)
        changed = False
        new_base_url = None
        if base_url is not None:
            if not base_url.strip() or len(base_url) > 2048:
                raise ProviderError(ProviderErrorCode.INCOMPLETE_CONFIGURATION)
            new_base_url = base_url.strip()
            new_endpoint = _configured_endpoint(new_base_url)
            if ProviderCredential.get_owned(session, user_id, connection.id) is not None:
                current_endpoint = _configured_endpoint(connection.base_url)
                current_origin = (
                    current_endpoint.scheme,
                    current_endpoint.host,
                    current_endpoint.port,
                )
                new_origin = (
                    new_endpoint.scheme,
                    new_endpoint.host,
                    new_endpoint.port,
                )
                if new_origin != current_origin:
                    raise ValueError(
                        "Remove the stored API key before changing the endpoint origin."
                    )
        if name is not None:
            if not name.strip() or len(name.strip()) > 100:
                raise ProviderError(ProviderErrorCode.INCOMPLETE_CONFIGURATION)
            connection.name = name.strip()
            changed = True
        if new_base_url is not None:
            connection.base_url = new_base_url
            changed = True
        if token_limit_parameter is not None:
            if token_limit_parameter not in {"max_tokens", "max_completion_tokens"}:
                raise ProviderError(ProviderErrorCode.INCOMPLETE_CONFIGURATION)
            configuration = dict(connection.configuration or {})
            configuration["token_limit_parameter"] = token_limit_parameter
            connection.configuration = configuration
            changed = True
        if changed:
            connection.advance_config_revision()
        session.commit()
        session.refresh(connection)
        return self._connection_value(connection, session)

    def remove_connection(self, session, user_id: int, connection_id: str) -> None:
        connection = self._owned_connection(session, user_id, connection_id)
        connection.mark_removed(session, utc_now())
        session.commit()

    def set_local_only(self, session, user_id: int, enabled: bool) -> bool:
        preference = session.get(UserModelPreference, user_id)
        if preference is None:
            preference = UserModelPreference(user_id=user_id, local_only=enabled)
            session.add(preference)
        else:
            preference.local_only = enabled
        session.commit()
        return bool(preference.local_only)

    def set_credential(self, session, user_id: int, connection_id: str, value) -> None:
        connection = self._owned_connection(session, user_id, connection_id)
        if connection.provider_type != ProviderId.OPENAI_COMPATIBLE.value:
            raise ProviderError(ProviderErrorCode.UNSUPPORTED_CAPABILITY)
        self.secret_store.save_credential(session, user_id, connection.id, value)
        session.commit()

    def delete_credential(self, session, user_id: int, connection_id: str) -> bool:
        self._owned_connection(session, user_id, connection_id)
        self.secret_store.delete_credential(session, user_id, connection_id)
        session.commit()
        return ProviderCredential.get_owned(session, user_id, connection_id) is not None

    def save_role(
        self,
        session,
        user_id: int,
        role: str,
        connection_id: str,
        model_id: str,
    ) -> dict[str, object]:
        try:
            normalized_role = ModelRole(role)
        except (TypeError, ValueError):
            raise ProviderError(ProviderErrorCode.INCOMPLETE_CONFIGURATION) from None
        connection = self._owned_connection(session, user_id, connection_id)
        model_id = _safe_identifier(model_id)
        selection = ModelRoleSelection.get_for_user(session, user_id, normalized_role.value)
        if selection is None:
            selection = ModelRoleSelection(
                user_id=user_id,
                role=normalized_role.value,
                connection_id=connection.id,
                model_id=model_id,
            )
            session.add(selection)
        else:
            selection.connection_id = connection.id
            selection.model_id = model_id
        session.commit()
        return {
            "role": normalized_role.value,
            "connection_id": connection.id,
            "connection_name": connection.name,
            "provider_type": connection.provider_type,
            "model_id": model_id,
            "available": True,
        }

    def clear_role(self, session, user_id: int, role: str) -> bool:
        try:
            normalized_role = ModelRole(role)
        except (TypeError, ValueError):
            raise ProviderError(ProviderErrorCode.INCOMPLETE_CONFIGURATION) from None
        selection = ModelRoleSelection.get_for_user(session, user_id, normalized_role.value)
        if selection is None:
            return False
        session.delete(selection)
        session.commit()
        return True

    def _adapter_context(self, session, user_id: int, connection_id: str):
        connection = self._owned_connection(session, user_id, connection_id)
        preference = UserModelPreference.get_or_default(session, user_id)
        provider_id = ProviderId(connection.provider_type)
        credential = self.secret_store.get_credential(session, user_id, connection_id)
        context = ProviderConnectionContext(
            user_id=user_id,
            connection_id=connection.id,
            provider_id=provider_id,
            config_revision=connection.config_revision,
            local_only=bool(preference.local_only),
            base_url=connection.base_url,
            credential=credential,
        )
        if provider_id is ProviderId.OLLAMA:
            adapter = OllamaAdapter(self.transport, embed_on_cpu=True)
        else:
            parameter = (connection.configuration or {}).get("token_limit_parameter", "max_tokens")
            adapter = OpenAICompatibleAdapter(
                self.transport,
                token_limit_parameter=parameter if parameter in {"max_tokens", "max_completion_tokens"} else "max_tokens",
            )
        return connection, adapter, context

    async def test_connection(self, session, user_id: int, connection_id: str) -> dict[str, object]:
        self._owned_connection(session, user_id, connection_id)
        started = time.perf_counter()
        try:
            _connection, adapter, context = self._adapter_context(session, user_id, connection_id)
            health = await adapter.health_check(context)
            elapsed = max(0.0, round((time.perf_counter() - started) * 1000, 1))
            if health.available:
                return {"status": "connected", "latency_ms": elapsed}
            code = health.error_code or ProviderErrorCode.UNAVAILABLE
            return {
                "status": _test_status(code),
                "error_code": code.value,
                "message": ProviderError(code).safe_message,
                "latency_ms": elapsed,
            }
        except asyncio.CancelledError:
            raise
        except Exception as error:
            normalized = normalize_provider_error(error)
            elapsed = max(0.0, round((time.perf_counter() - started) * 1000, 1))
            return {
                "status": _test_status(normalized.code),
                "error_code": normalized.code.value,
                "message": normalized.safe_message,
                "latency_ms": elapsed,
            }

    async def list_models(self, session, user_id: int, connection_id: str) -> list[dict[str, str | None]]:
        _connection, adapter, context = self._adapter_context(session, user_id, connection_id)
        models = await adapter.list_models(context)
        return [{"id": model.id, "display_name": model.display_name} for model in models]

    async def capabilities(self, session, user_id: int, connection_id: str, model_id: str) -> dict[str, object]:
        connection = self._owned_connection(session, user_id, connection_id)
        model_id = _safe_identifier(model_id)
        cache = connection.current_capability_cache(session, model_id)
        if cache is None:
            _connection, adapter, context = self._adapter_context(session, user_id, connection_id)
            capabilities = await adapter.get_capabilities(context, model_id)
            cache = ProviderCapabilityCache(
                user_id=user_id,
                connection_id=connection.id,
                config_revision=connection.config_revision,
                model_id=model_id,
                context_length=capabilities.context_length,
                context_length_source=capabilities.context_length_source.value,
                checked_at=utc_now(),
            )
            for field in _CAPABILITY_FIELDS:
                value = getattr(capabilities, field)
                setattr(cache, field, value.state.value)
                setattr(cache, f"{field}_source", value.source.value)
            session.add(cache)
            session.commit()
        return _capability_value(cache)

    def chat_role(self, session, user_id: int) -> ModelRoleSelection | None:
        return ModelRoleSelection.get_for_user(session, user_id, ModelRole.CHAT.value)

    def resolve_role(self, session, user_id: int, role: ModelRole | str):
        """Return the adapter and context bound to a role, or None when unset."""
        selection = ModelRoleSelection.get_for_user(session, user_id, ModelRole(role).value)
        if selection is None:
            return None
        connection, adapter, context = self._adapter_context(
            session, user_id, selection.connection_id
        )
        return {
            "model_id": selection.model_id,
            "connection_id": connection.id,
            "connection_name": connection.name,
            "provider_type": connection.provider_type,
            "adapter": adapter,
            "context": context,
            "locality": _public_locality(connection),
        }

    def resolve_chat(self, session, user_id: int):
        return self.resolve_role(session, user_id, ModelRole.CHAT)

    async def detect_local(self, user_id: int) -> dict[str, object]:
        """Look for Ollama at its standard local address without saving anything."""
        context = ProviderConnectionContext(
            user_id=user_id,
            connection_id="detect",
            provider_id=ProviderId.OLLAMA,
            config_revision=0,
            base_url=config.ollama_url,
        )
        adapter = OllamaAdapter(self.transport)
        try:
            models = await adapter.list_models(context)
        except ProviderError as error:
            return {"running": False, "error_code": error.code.value, "models": []}
        described = []
        for model in models[:40]:
            try:
                facts = await adapter.get_capabilities(context, model.id)
            except ProviderError:
                continue
            embeds = facts.embeddings.state is CapabilityState.SUPPORTED
            acts = facts.tools.state is CapabilityState.SUPPORTED
            described.append(
                {
                    "id": model.id,
                    "size": model.metadata.get("size"),
                    "tools": acts,
                    "embedding": embeds,
                    "chat": acts or not embeds,
                }
            )
        return {"running": True, "models": described}

    def use_local(
        self, session, user_id: int, chat_model: str, embedding_model: str | None
    ) -> dict[str, object]:
        """Connect the local Ollama and bind its models to roles in one step."""
        connection = (
            session.query(ProviderConnection)
            .filter_by(
                user_id=user_id,
                provider_type=ProviderId.OLLAMA.value,
                base_url=config.ollama_url,
                deleted_at=None,
            )
            .first()
        )
        if connection is not None:
            connection_id = connection.id
        else:
            taken = {
                name for (name,) in session.query(ProviderConnection.name).filter_by(user_id=user_id)
            }
            name = next(
                candidate
                for candidate in ("This computer", *(f"This computer {n}" for n in range(2, 999)))
                if candidate not in taken
            )
            connection_id = self.create_connection(
                session, user_id, name=name, provider_type=ProviderId.OLLAMA.value
            )["id"]
        self.save_role(session, user_id, ModelRole.CHAT.value, connection_id, chat_model)
        if embedding_model:
            self.save_role(session, user_id, ModelRole.EMBEDDING.value, connection_id, embedding_model)
        return self.snapshot(session, user_id)


def _test_status(code: ProviderErrorCode) -> str:
    if code is ProviderErrorCode.LOCAL_ONLY_BLOCKED:
        return "blocked_by_local_only"
    if code is ProviderErrorCode.AUTHENTICATION_FAILED:
        return "authentication_failed"
    if code is ProviderErrorCode.NEEDS_REENTRY:
        return "needs_credential_reentry"
    if code is ProviderErrorCode.CONNECTION_REMOVED:
        return "unavailable"
    return "unavailable"


def _capability_value(cache: ProviderCapabilityCache) -> dict[str, object]:
    result: dict[str, object] = {
        "model_id": cache.model_id,
        "context_length": cache.context_length,
        "context_length_source": cache.context_length_source,
        "checked_at": cache.checked_at.isoformat() if cache.checked_at else None,
    }
    for field in _CAPABILITY_FIELDS:
        result[field] = {
            "state": getattr(cache, field),
            "source": getattr(cache, f"{field}_source"),
        }
    return result


_production_provider_service: ProviderService | None = None


def get_provider_service() -> ProviderService:
    """Construct the production service only when an authenticated route uses it."""
    global _production_provider_service
    if _production_provider_service is None:
        _production_provider_service = ProviderService()
    return _production_provider_service
