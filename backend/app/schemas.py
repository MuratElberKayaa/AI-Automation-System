from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


IysStatusType = Literal[
    "REGISTERED", "EXEMPT", "OPTED_OUT", "UNVERIFIED", "PENDING", "REJECTED"
]

KvkkBasisType = Literal[
    "EXPLICIT_CONSENT",
    "LEGITIMATE_INTEREST_DOCUMENTED",
    "CONTRACT_PRELIMINARY",
    "PUBLIC_CORPORATE_CONTACT",
    "UNSPECIFIED",
]

UserRoleType = Literal["ADMIN", "SALES", "VIEWER"]


class LoginRequest(BaseModel):
    """Kullanıcı giriş isteği."""

    username: str = Field(..., min_length=2, max_length=100)
    password: str = Field(..., min_length=4, max_length=200)


class UserRead(BaseModel):
    """Oturum açmış kullanıcı profili (parola bilgisi içermez)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    full_name: str
    role: UserRoleType
    is_active: bool


class LoginResponse(BaseModel):
    """Başarılı oturum açma yanıtı."""

    user: UserRead
    access_token: str
    token_type: str = "bearer"
    csrf_token: str
    test_endpoints_enabled: bool = False


class AuthMeResponse(BaseModel):
    """Mevcut oturum durumu yanıtı."""

    user: UserRead
    test_endpoints_enabled: bool = False


class CompanyRead(BaseModel):
    """Firma okuma şeması."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    company_name: str
    sector: str
    company_type: str | None = None
    website: str | None = None
    email_address: str
    email_type: str | None = None
    target_service: str | None = None
    data_source: str | None = None
    iys_status: str
    kvkk_legal_basis: str | None = None
    kvkk_basis_type: str | None = None
    etk_exemption_verified: bool = False
    is_test: bool = False
    send_eligibility: bool
    opted_out_at: datetime | None = None
    created_at: datetime


class CompanyImportError(BaseModel):
    """CSV içe aktarma satır hata detayı."""

    row: int
    email_address: str | None = None
    reason: str


class CompanyImportResponse(BaseModel):
    """CSV içe aktarma özet yanıtı."""

    added: int
    skipped_duplicate: int
    skipped_suppressed: int = 0
    errors: list[CompanyImportError]


class CompanyEligibilityUpdate(BaseModel):
    """Firma gönderim uygunluğu, İYS ve KVKK güncelleme şeması."""

    iys_status: IysStatusType | None = None
    kvkk_legal_basis: str | None = None
    kvkk_basis_type: KvkkBasisType | None = None
    etk_exemption_verified: bool | None = None
    is_test: bool | None = None
    send_eligibility: bool


class SuppressRequest(BaseModel):
    """Merkezi ret listesine ekleme isteği."""

    reason: str = Field(default="MANUAL_OPT_OUT", min_length=2, max_length=100)
    notes: str | None = Field(default=None, max_length=1000)


class SuppressResponse(BaseModel):
    """Merkezi ret işlemi sonucu."""

    suppressed_email: str
    affected_companies: int
    cancelled_emails: int


class SuppressionEntryRead(BaseModel):
    """Ret listesi kaydı."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    email_address: str
    company_id: int | None = None
    reason: str
    source: str
    notes: str | None = None
    created_at: datetime


class CampaignScheduleRequest(BaseModel):
    """Kampanya kuyruğa alma istek şeması."""

    sector_key: str = Field(..., min_length=1, max_length=100)
    batch_limit: int = Field(default=40, ge=1, le=40)


class ScheduledEmailItem(BaseModel):
    """Kuyruğa alınan tekil e-posta özeti."""

    outbound_email_id: int
    company_id: int
    company_name: str
    email_address: str
    message_id: str
    scheduled_at: datetime


class CampaignScheduleResponse(BaseModel):
    """Kampanya kuyruğa alma sonuç şeması."""

    sector_key: str
    template_id: int
    daily_limit: int
    already_used_today: int
    remaining_quota_before: int
    scheduled_count: int
    remaining_quota_after: int
    scheduled_emails: list[ScheduledEmailItem]


class RecoverStaleResponse(BaseModel):
    """Yarım kalmış PROCESSING kayıtlarının kurtarılma özeti."""

    recovered_to_uncertain: int
    stale_minutes: int


class StatsResponse(BaseModel):
    """Sistem istatistikleri yanıt şeması."""

    daily_limit: int
    sent_today: int
    queued_today: int
    remaining_daily_quota: int
    total_queued: int
    eligible_companies_count: int
    total_companies_count: int
    inbound_replies_count: int
    new_replies_count: int
    suppressed_count: int = 0
    uncertain_emails_count: int = 0
    hourly_limit: int = 100
    sent_last_hour: int = 0
    five_min_limit: int = 10
    sent_last_5_min: int = 0
    one_min_identical_limit: int = 20


SalesStatusType = Literal[
    "WAITING_MANUAL_REPLY",
    "REPLIED",
    "PROPOSAL_SENT",
    "CALLED",
    "CLOSED",
]


class ReplyCompanyInfo(BaseModel):
    """Yanıt ile ilişkili firma özeti."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    company_name: str
    sector: str
    target_service: str | None = None
    email_address: str
    iys_status: str
    send_eligibility: bool = False


class ReplyOutboundInfo(BaseModel):
    """Yanıtın eşleştiği giden kampanya e-postası özeti."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    subject: str
    body_rendered: str
    sent_at: datetime | None = None
    message_id: str


class ManualResponseRead(BaseModel):
    """Temsilcinin gönderdiği manuel yanıt kaydı."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    inbound_reply_id: int
    responder_name: str
    response_subject: str
    response_body: str
    sent_message_id: str | None = None
    delivery_mode: str = "REAL_SMTP"
    status: str = "SENT"
    error_code: str | None = None
    error_log: str | None = None
    sent_at: datetime


class InboundReplyDetail(BaseModel):
    """Gelen yanıt + firma + ilk kampanya maili + manuel yanıt geçmişi."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    company_id: int | None = None
    outbound_email_id: int | None = None
    sender_email: str
    subject: str | None = None
    body_text: str | None = None
    in_reply_to: str | None = None
    references_header: str | None = None
    classification: str | None = None
    sales_status: str
    assigned_to: str | None = None
    is_test: bool = False
    received_at: datetime
    company: ReplyCompanyInfo | None = None
    outbound_email: ReplyOutboundInfo | None = None
    manual_responses: list[ManualResponseRead] = Field(default_factory=list)


class ReplyRespondRequest(BaseModel):
    """Manuel yanıt gönderme isteği."""

    responder_name: str = Field(..., min_length=2, max_length=150)
    response_subject: str = Field(..., min_length=1, max_length=500)
    response_body: str = Field(..., min_length=1)


class ReplyRespondResponse(BaseModel):
    """Manuel yanıt gönderme sonucu."""

    manual_response: ManualResponseRead
    sales_status: str
    delivery_status: str = "SENT"
    dry_run: bool
    message: str


class ReplyStatusUpdate(BaseModel):
    """Satış durumu güncelleme isteği."""

    sales_status: SalesStatusType


class SimulateInboundRequest(BaseModel):
    """Test amaçlı gelen müşteri yanıtı simülasyon isteği (yalnızca test modu)."""

    outbound_email_id: int | None = None
    company_id: int | None = None
    sender_email: str | None = None
    subject: str | None = None
    body_text: str = Field(
        default="Merhaba, tesisimiz için su arıtma sistemi fiyat teklifi ve keşif talep ediyoruz."
    )
    classification: str = Field(default="TEKLIF_TALEBI")


class AuditLogRead(BaseModel):
    """Denetim kaydı okuma şeması."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    actor_username: str
    actor_role: str | None = None
    action: str
    resource_type: str
    resource_id: str | None = None
    ip_address: str | None = None
    details: dict[str, Any] | None = None
    created_at: datetime
