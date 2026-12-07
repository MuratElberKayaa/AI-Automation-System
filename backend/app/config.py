"""Merkezi uygulama yapılandırması ve güvenli başlatma kontrolleri (FAZ 5.2)."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlparse

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PLACEHOLDER_PREFIXES = ("change_me", "your_", "placeholder", "example", "replace_me")
MAX_ALLOWED_DAILY_EMAIL_LIMIT = 40
MAX_ALLOWED_HOURLY_EMAIL_LIMIT = 100
MAX_ALLOWED_FIVE_MIN_EMAIL_LIMIT = 10
MAX_ALLOWED_ONE_MIN_IDENTICAL_LIMIT = 20


def is_placeholder_or_empty(value: str | None) -> bool:
    """Değerin boş veya varsayılan placeholder olup olmadığını kontrol eder."""
    if value is None:
        return True
    cleaned = value.strip()
    if not cleaned:
        return True
    lowered = cleaned.lower()
    return any(lowered.startswith(prefix) for prefix in PLACEHOLDER_PREFIXES)


class Settings(BaseSettings):
    """Uygulama yapılandırma ayarları (.env veya ortam değişkenlerinden okunur)."""

    app_env: str = Field(default="production")
    allow_test_endpoints: bool = Field(default=False)
    cookie_secure: bool = Field(default=False)
    rate_limit_enabled: bool = Field(default=True)

    database_url: str = Field(default="")
    api_secret_key: str = Field(default="")
    session_expire_minutes: int = Field(default=480, ge=15, le=1440)

    auth_admin_username: str = Field(default="admin")
    auth_admin_password: str = Field(default="")
    auth_sales_username: str = Field(default="satis")
    auth_sales_password: str = Field(default="")

    n8n_basic_auth_password: str = Field(default="")
    n8n_encryption_key: str = Field(default="")
    internal_api_token: str = Field(default="")

    daily_email_limit: int = Field(default=40, ge=1, le=MAX_ALLOWED_DAILY_EMAIL_LIMIT)
    hourly_email_limit: int = Field(default=100, ge=1, le=MAX_ALLOWED_HOURLY_EMAIL_LIMIT)
    five_min_email_limit: int = Field(default=10, ge=1, le=MAX_ALLOWED_FIVE_MIN_EMAIL_LIMIT)
    one_min_identical_limit: int = Field(default=20, ge=1, le=MAX_ALLOWED_ONE_MIN_IDENTICAL_LIMIT)
    min_send_delay_seconds: int = Field(default=240, ge=60, le=3600)
    max_send_delay_seconds: int = Field(default=480, ge=60, le=7200)

    smtp_host: str = Field(default="mail.bogazicisu.com")
    smtp_port: int = Field(default=465)
    smtp_secure: bool = Field(default=True)
    smtp_user: str = Field(default="info@bogazicisu.com")
    smtp_password: str = Field(default="")
    smtp_from_email: str = Field(default="info@bogazicisu.com")
    smtp_from_name: str = Field(default="Boğaziçi Su Arıtım Teknolojileri")
    smtp_allow_production_send: bool = Field(default=False)

    imap_host: str = Field(default="mail.bogazicisu.com")
    imap_port: int = Field(default=993)
    imap_user: str = Field(default="info@bogazicisu.com")
    imap_password: str = Field(default="")

    csv_max_file_size_bytes: int = Field(default=2 * 1024 * 1024, ge=1024)
    csv_max_rows: int = Field(default=2000, ge=1, le=10000)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("daily_email_limit")
    @classmethod
    def enforce_daily_limit_cap(cls, value: int) -> int:
        if value > MAX_ALLOWED_DAILY_EMAIL_LIMIT:
            raise ValueError(
                f"DAILY_EMAIL_LIMIT {MAX_ALLOWED_DAILY_EMAIL_LIMIT} adedi aşamaz."
            )
        return value

    @field_validator("smtp_port")
    @classmethod
    def validate_smtp_port(cls, value: int) -> int:
        if value not in (465, 587, 25, 2525):
            raise ValueError("Desteklenmeyen SMTP_PORT değeri.")
        return value


def validate_runtime_settings(
    cfg: Settings,
    *,
    env_file_path: Path | None = None,
    require_env_file: bool = False,
) -> list[str]:
    """Zorunlu ortam değişkenlerini ve gizli anahtar güvenliğini doğrular.

    Production modunda kritik eksiklik veya varsayılan şifre varsa RuntimeError fırlatır.
    Gizli değerlerin kendisi asla hata mesajına yazılmaz.
    """
    errors: list[str] = []
    warnings: list[str] = []

    if require_env_file and env_file_path is not None and not env_file_path.is_file():
        if not os.getenv("DATABASE_URL") or not os.getenv("API_SECRET_KEY"):
            errors.append(
                "Ortam yapılandırma dosyası (.env) bulunamadı ve zorunlu ortam değişkenleri eksik."
            )

    if not cfg.database_url.strip():
        errors.append("DATABASE_URL tanımlı değil.")
    else:
        parsed = urlparse(cfg.database_url)
        if parsed.scheme.startswith("postgresql") and is_placeholder_or_empty(
            parsed.password
        ):
            errors.append(
                "DATABASE_URL içindeki PostgreSQL parolası eksik veya varsayılan (change_me_*) değerde."
            )

    if is_placeholder_or_empty(cfg.api_secret_key) or len(cfg.api_secret_key.strip()) < 24:
        errors.append(
            "API_SECRET_KEY eksik, varsayılan veya 24 karakterden kısa."
        )

    if cfg.max_send_delay_seconds < cfg.min_send_delay_seconds:
        errors.append("MAX_SEND_DELAY_SECONDS, MIN_SEND_DELAY_SECONDS değerinden küçük olamaz.")

    if cfg.internal_api_token and (
        is_placeholder_or_empty(cfg.internal_api_token)
        or len(cfg.internal_api_token.strip()) < 32
    ):
        errors.append(
            "INTERNAL_API_TOKEN tanımlanmışsa en az 32 karakterli rastgele bir değer olmalıdır."
        )

    if cfg.smtp_port == 465 and not cfg.smtp_secure:
        errors.append("SMTP_PORT=465 için SMTP_SECURE=true olmalıdır (SSL/TLS).")
    if cfg.smtp_port == 587 and cfg.smtp_secure:
        errors.append("SMTP_PORT=587 için SMTP_SECURE=false olmalıdır (STARTTLS).")

    is_prod = cfg.app_env.lower() == "production"

    if is_prod:
        if is_placeholder_or_empty(cfg.auth_admin_password) or len(cfg.auth_admin_password.strip()) < 10:
            errors.append(
                "AUTH_ADMIN_PASSWORD production ortamında en az 10 karakterli güvenli parola olmalıdır."
            )
        if cfg.auth_sales_password and (
            is_placeholder_or_empty(cfg.auth_sales_password)
            or len(cfg.auth_sales_password.strip()) < 10
        ):
            errors.append(
                "AUTH_SALES_PASSWORD production ortamında en az 10 karakterli güvenli parola olmalıdır."
            )
        if cfg.n8n_basic_auth_password and is_placeholder_or_empty(cfg.n8n_basic_auth_password):
            errors.append("N8N_BASIC_AUTH_PASSWORD varsayılan (change_me_*) değerde olamaz.")
        if cfg.n8n_encryption_key and (
            is_placeholder_or_empty(cfg.n8n_encryption_key)
            or len(cfg.n8n_encryption_key.strip()) < 32
        ):
            errors.append("N8N_ENCRYPTION_KEY en az 32 karakter olmalıdır.")
        if cfg.smtp_allow_production_send and is_placeholder_or_empty(cfg.smtp_password):
            errors.append(
                "SMTP_ALLOW_PRODUCTION_SEND=true iken SMTP_PASSWORD boş veya varsayılan (change_me_*) olamaz."
            )

    if is_placeholder_or_empty(cfg.smtp_password):
        warnings.append("SMTP_PASSWORD ayarlanmamış; gerçek SMTP gönderimi kilitli (dry-run).")

    if errors:
        raise RuntimeError(
            "Güvenli başlatma doğrulaması başarısız:\n- " + "\n- ".join(errors)
        )

    return warnings


def create_settings() -> Settings:
    return Settings()


settings = create_settings()
