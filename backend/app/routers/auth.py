"""Kimlik doğrulama ve oturum yönetimi endpointleri (FAZ 5.5)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models import User
from app.schemas import AuthMeResponse, LoginRequest, LoginResponse, UserRead
from app.security import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    create_access_token,
    generate_csrf_token,
    get_client_ip,
    get_current_user,
    verify_password,
    write_audit_log,
)

router = APIRouter(prefix="/api/auth", tags=["Kimlik Doğrulama"])


@router.post(
    "/login",
    response_model=LoginResponse,
    summary="Kullanıcı girişi yap ve güvenli oturum aç",
)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> LoginResponse:
    """Kullanıcı adı ve parola doğrulayıp HttpOnly oturum çerezi + CSRF token üretir."""
    username = payload.username.strip()
    user = (
        await db.execute(select(User).where(User.username == username))
    ).scalar_one_or_none()

    client_ip = get_client_ip(request)
    if not user or not user.is_active or not verify_password(payload.password, user.password_hash):
        await write_audit_log(
            db,
            actor_username=username or "unknown",
            actor_role=None,
            action="AUTH_LOGIN_FAILED",
            resource_type="auth",
            ip_address=client_ip,
            details={"reason": "invalid_credentials"},
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Kullanıcı adı veya parola hatalı.",
        )

    access_token = create_access_token(user)
    csrf_token = generate_csrf_token()
    max_age = settings.session_expire_minutes * 60

    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=access_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=max_age,
        path="/",
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        httponly=False,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=max_age,
        path="/",
    )

    await write_audit_log(
        db,
        actor_username=user.username,
        actor_role=user.role,
        action="AUTH_LOGIN_SUCCESS",
        resource_type="auth",
        resource_id=str(user.id),
        ip_address=client_ip,
    )
    await db.commit()

    return LoginResponse(
        user=UserRead.model_validate(user),
        access_token=access_token,
        csrf_token=csrf_token,
        test_endpoints_enabled=settings.allow_test_endpoints and user.role == "ADMIN",
    )


@router.post(
    "/logout",
    status_code=status.HTTP_200_OK,
    summary="Oturumu güvenli şekilde sonlandır",
)
async def logout(
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    response.delete_cookie(CSRF_COOKIE_NAME, path="/")
    await write_audit_log(
        db,
        actor_username=current_user.username,
        actor_role=current_user.role,
        action="AUTH_LOGOUT",
        resource_type="auth",
        resource_id=str(current_user.id),
        ip_address=get_client_ip(request),
    )
    await db.commit()
    return {"status": "logged_out"}


@router.get(
    "/me",
    response_model=AuthMeResponse,
    summary="Aktif kullanıcı oturum bilgisini getir",
)
async def get_me(current_user: User = Depends(get_current_user)) -> AuthMeResponse:
    return AuthMeResponse(
        user=UserRead.model_validate(current_user),
        test_endpoints_enabled=settings.allow_test_endpoints
        and current_user.role == "ADMIN",
    )
