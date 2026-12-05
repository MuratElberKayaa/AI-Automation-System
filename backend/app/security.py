"""Kimlik doğrulama, RBAC, CSRF koruması ve denetim kaydı yardımcıları (FAZ 5.5)."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
import jwt
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import is_placeholder_or_empty, settings
from app.database import get_db
from app.models import AuditLog, User

SESSION_COOKIE_NAME = "bogazici_session"
CSRF_COOKIE_NAME = "bogazici_csrf"
CSRF_HEADER_NAME = "X-CSRF-Token"
JWT_ALGORITHM = "HS256"
SAFE_HTTP_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def hash_password(plain_password: str) -> str:
    """Parolayı bcrypt ile güvenli biçimde hash'ler."""
    return bcrypt.hashpw(plain_password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Düz metin parolayı bcrypt hash'iyle sabit zamanlı doğrular."""
    try:
        return bcrypt.checkpw(
            plain_password.encode("utf-8"), password_hash.encode("utf-8")
        )
    except (ValueError, TypeError):
        return False


def create_access_token(user: User, expires_minutes: int | None = None) -> str:
    """Kullanıcı oturumu için imzalı JWT üretir."""
    ttl = expires_minutes or settings.session_expire_minutes
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user.username,
        "uid": user.id,
        "role": user.role,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=ttl)).timestamp()),
    }
    return jwt.encode(payload, settings.api_secret_key, algorithm=JWT_ALGORITHM)


def generate_csrf_token() -> str:
    """Rastgele CSRF koruma anahtarı üretir."""
    return secrets.token_urlsafe(32)


def decode_access_token(token: str) -> dict[str, Any]:
    """İmzalı JWT oturum token'ını doğrular."""
    try:
        return jwt.decode(token, settings.api_secret_key, algorithms=[JWT_ALGORITHM])
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Oturum geçersiz veya süresi dolmuş. Lütfen tekrar giriş yapın.",
        ) from exc


def get_client_ip(request: Request) -> str:
    """İstemci IP adresini güvenli şekilde alır."""
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    if request.client and request.client.host:
        return request.client.host[:64]
    return "unknown"


async def write_audit_log(
    db: AsyncSession,
    *,
    actor_username: str,
    actor_role: str | None,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    ip_address: str | None = None,
    details: dict[str, Any] | None = None,
) -> AuditLog:
    """İşlem bazlı denetim kaydını veritabanına ekler (hassas veri içermez)."""
    entry = AuditLog(
        actor_username=actor_username,
        actor_role=actor_role,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id) if resource_id is not None else None,
        ip_address=ip_address,
        details=details,
    )
    db.add(entry)
    return entry


async def get_current_user(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> User:
    """Bearer token veya HttpOnly oturum çerezi üzerinden aktif kullanıcıyı doğrular.

    Çerez tabanlı oturumlarda state-changing (POST/PATCH/PUT/DELETE) istekleri
    için Double-Submit CSRF doğrulaması zorunludur.
    """
    auth_header = request.headers.get("Authorization", "")
    token: str | None = None
    used_cookie = False

    if auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()
    else:
        cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
        if cookie_token:
            token = cookie_token
            used_cookie = True

    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bu işlem için kimlik doğrulaması gereklidir.",
        )

    if used_cookie and request.method.upper() not in SAFE_HTTP_METHODS:
        csrf_cookie = request.cookies.get(CSRF_COOKIE_NAME, "")
        csrf_header = request.headers.get(CSRF_HEADER_NAME, "")
        if (
            not csrf_cookie
            or not csrf_header
            or not secrets.compare_digest(csrf_cookie, csrf_header)
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="CSRF doğrulaması başarısız. Sayfayı yenileyip tekrar deneyin.",
            )

    payload = decode_access_token(token)
    username = payload.get("sub")
    if not username:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Geçersiz oturum bilgisi.",
        )

    user = (
        await db.execute(select(User).where(User.username == username))
    ).scalar_one_or_none()
    if not user or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Kullanıcı hesabı aktif değil veya bulunamadı.",
        )

    return user


def require_roles(*allowed_roles: str) -> Callable:
    """Belirtilen rollere sahip olmayan kullanıcıları HTTP 403 ile reddeder."""

    async def _role_dependency(user: User = Depends(get_current_user)) -> User:
        if user.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Bu işlem için yetkiniz bulunmamaktadır.",
            )
        return user

    return _role_dependency


async def ensure_default_users(db: AsyncSession) -> None:
    """Ortam değişkenlerinde tanımlı başlangıç kullanıcılarını idempotent olarak oluşturur."""
    seed_specs = [
        (
            settings.auth_admin_username.strip(),
            "Sistem Yöneticisi",
            settings.auth_admin_password,
            "ADMIN",
        ),
        (
            settings.auth_sales_username.strip(),
            "Satış Temsilcisi",
            settings.auth_sales_password,
            "SALES",
        ),
    ]

    changed = False
    for username, full_name, password, role in seed_specs:
        if not username or is_placeholder_or_empty(password):
            continue
        existing = (
            await db.execute(select(User).where(User.username == username))
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                User(
                    username=username,
                    full_name=full_name,
                    password_hash=hash_password(password),
                    role=role,
                    is_active=True,
                )
            )
            changed = True

    if changed:
        await db.commit()
