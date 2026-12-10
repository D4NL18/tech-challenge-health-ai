"""
==================================================================================================
MÓDULO: app/core/security.py — Autenticação Cookie HttpOnly (`__session`), RBAC e CSRF (F9 9.1)
==================================================================================================
Objetivo:
    Centralizar a autenticação e autorização do backend (ADR-008):
      - Papéis `Role.ADMIN` e `Role.MEDICO` (`AuthUser`);
      - Validação de credenciais em tempo constante (`hmac.compare_digest`), sem defaults inseguros;
      - Emissão/validação de JWT HS256 com claims mínimas (`sub`, `role`, `iat`, `exp`);
      - Cookie first-party `__session` (`HttpOnly`, `Secure`, `SameSite=Strict`, `Path=/`);
      - Proteção CSRF via header `X-Requested-With` em métodos mutáveis (`POST/PUT/PATCH/DELETE`).
==================================================================================================
"""

from __future__ import annotations

import hmac
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from typing import Final

import jwt
from fastapi import Depends, Request, Response
from pydantic import BaseModel, ConfigDict

from app.core.exception_handlers import ApiHttpError
from app.core.settings import AssistantSettings, get_settings

SESSION_COOKIE_NAME: Final[str] = "__session"
JWT_ALGORITHM: Final[str] = "HS256"
CSRF_HEADER_NAME: Final[str] = "X-Requested-With"
MUTABLE_HTTP_METHODS: Final[frozenset[str]] = frozenset({"POST", "PUT", "PATCH", "DELETE"})

AUTH_REQUIRED_CODE: Final[str] = "AUTH_REQUIRED"
AUTH_INVALID_CREDENTIALS_CODE: Final[str] = "AUTH_INVALID_CREDENTIALS"
FORBIDDEN_ROLE_CODE: Final[str] = "FORBIDDEN_ROLE"
CSRF_HEADER_MISSING_CODE: Final[str] = "CSRF_HEADER_MISSING"


class Role(StrEnum):
    """Papéis oficiais de acesso do sistema (ADR-008)."""

    ADMIN = "ADMIN"
    MEDICO = "MEDICO"


class AuthUser(BaseModel):
    """Identidade mínima do usuário autenticado (sem PII nem credenciais)."""

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    username: str
    role: Role


def _constant_time_equals(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def _resolve_settings(settings: AssistantSettings | None = None) -> AssistantSettings:
    return settings if settings is not None else get_settings()


def _require_jwt_secret(settings: AssistantSettings) -> str:
    if settings.jwt_secret is None:
        raise RuntimeError("JWT_SECRET não configurado no ambiente.")
    secret = settings.jwt_secret.get_secret_value().strip()
    if not secret:
        raise RuntimeError("JWT_SECRET não pode ser vazio.")
    return secret


def authenticate(
    username: str,
    password: str,
    settings: AssistantSettings | None = None,
) -> AuthUser | None:
    """
    Valida credenciais usando `hmac.compare_digest` contra contas configuradas em `settings`.
    Opera fail-closed: sem credenciais configuradas no ambiente, nunca aceita defaults inseguros.
    """
    resolved = _resolve_settings(settings)
    if not username or not password:
        return None

    accounts: list[tuple[str, str, Role]] = []
    if resolved.admin_username and resolved.admin_password is not None:
        admin_pw = resolved.admin_password.get_secret_value()
        if admin_pw:
            accounts.append((resolved.admin_username, admin_pw, Role.ADMIN))

    if resolved.doctor_username and resolved.doctor_password is not None:
        doctor_pw = resolved.doctor_password.get_secret_value()
        if doctor_pw:
            accounts.append((resolved.doctor_username, doctor_pw, Role.MEDICO))

    matched_user: AuthUser | None = None
    for expected_user, expected_pass, role in accounts:
        user_ok = _constant_time_equals(username, expected_user)
        pass_ok = _constant_time_equals(password, expected_pass)
        if user_ok and pass_ok:
            matched_user = AuthUser(username=expected_user, role=role)

    return matched_user


def create_access_token(
    user: AuthUser,
    settings: AssistantSettings | None = None,
    *,
    expires_minutes: int | None = None,
) -> str:
    """Gera JWT HS256 com claims estritamente mínimas (`sub`, `role`, `iat`, `exp`)."""
    resolved = _resolve_settings(settings)
    secret = _require_jwt_secret(resolved)
    ttl_minutes = expires_minutes if expires_minutes is not None else resolved.jwt_expire_minutes
    now = datetime.now(timezone.utc)
    exp = now + timedelta(minutes=max(1, int(ttl_minutes)))
    payload = {
        "sub": user.username,
        "role": user.role.value,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    return str(jwt.encode(payload, secret, algorithm=JWT_ALGORITHM))


def decode_access_token(
    token: str,
    settings: AssistantSettings | None = None,
) -> AuthUser:
    """Valida assinatura, expiração e claims mínimas do JWT e devolve `AuthUser`."""
    resolved = _resolve_settings(settings)
    try:
        secret = _require_jwt_secret(resolved)
        payload = jwt.decode(
            token,
            secret,
            algorithms=[JWT_ALGORITHM],
            options={"require": ["sub", "role", "iat", "exp"]},
        )
        subject = payload.get("sub")
        raw_role = payload.get("role")
        if not isinstance(subject, str) or not subject.strip():
            raise ValueError("Claim sub inválida.")
        role = Role(str(raw_role))
        return AuthUser(username=subject.strip(), role=role)
    except (jwt.PyJWTError, ValueError, RuntimeError) as exc:
        raise ApiHttpError(
            status_code=401,
            code=AUTH_REQUIRED_CODE,
            message="Autenticação necessária ou sessão expirada.",
        ) from exc


def set_auth_cookie(
    response: Response,
    token: str,
    *,
    secure: bool | None = None,
    max_age: int | None = None,
    settings: AssistantSettings | None = None,
) -> None:
    """Grava o cookie first-party `__session` (`HttpOnly`, `Secure`, `SameSite=Strict`, `Path=/`)."""
    resolved = _resolve_settings(settings)
    is_secure = resolved.cookie_secure if secure is None else bool(secure)
    cookie_max_age = resolved.jwt_expire_minutes * 60 if max_age is None else max(1, int(max_age))
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=cookie_max_age,
        path="/",
        httponly=True,
        secure=is_secure,
        samesite="strict",
    )


def clear_auth_cookie(
    response: Response,
    *,
    secure: bool | None = None,
    settings: AssistantSettings | None = None,
) -> None:
    """Remove o cookie `__session` emitindo `Max-Age=0` com os mesmos atributos de segurança."""
    resolved = _resolve_settings(settings)
    is_secure = resolved.cookie_secure if secure is None else bool(secure)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value="",
        max_age=0,
        expires=0,
        path="/",
        httponly=True,
        secure=is_secure,
        samesite="strict",
    )


def _extract_token(request: Request, settings: AssistantSettings) -> str | None:
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_token:
        return cookie_token

    if settings.allow_bearer_transition:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.lower().startswith("bearer "):
            bearer_token = auth_header[7:].strip()
            if bearer_token:
                return bearer_token

    return None


def get_current_user(request: Request) -> AuthUser:
    """Extrai e valida `AuthUser` do cookie `__session` (ou Bearer só se `ALLOW_BEARER_TRANSITION=true`)."""
    settings = _resolve_settings(getattr(request.app.state, "settings", None))
    token = _extract_token(request, settings)
    if not token:
        raise ApiHttpError(
            status_code=401,
            code=AUTH_REQUIRED_CODE,
            message="Autenticação necessária.",
        )
    return decode_access_token(token, settings=settings)


def require_role(*roles: Role) -> Callable[..., AuthUser]:
    """Dependência FastAPI de autorização RBAC: 401 sem sessão válida, 403 se papel fora de `roles`."""
    allowed_roles = frozenset(roles)

    def _dependency(user: AuthUser = Depends(get_current_user)) -> AuthUser:
        if user.role not in allowed_roles:
            raise ApiHttpError(
                status_code=403,
                code=FORBIDDEN_ROLE_CODE,
                message="Permissão insuficiente para executar esta operação.",
            )
        return user

    return _dependency


def require_csrf_header(request: Request) -> None:
    """Defesa CSRF complementar ao `SameSite=Strict`: exige `X-Requested-With` em métodos mutáveis."""
    if request.method.upper() not in MUTABLE_HTTP_METHODS:
        return
    header_value = request.headers.get(CSRF_HEADER_NAME, "").strip()
    if not header_value:
        raise ApiHttpError(
            status_code=403,
            code=CSRF_HEADER_MISSING_CODE,
            message="Cabeçalho de proteção CSRF ausente.",
        )
