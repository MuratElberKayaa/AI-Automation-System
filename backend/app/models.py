from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class Company(Base):
    """Müşteri / firma havuzu tablosu."""

    __tablename__ = "companies"
    __table_args__ = (
        CheckConstraint(
            "iys_status IN ('REGISTERED', 'EXEMPT', 'OPTED_OUT', 'UNVERIFIED', 'PENDING', 'REJECTED')",
            name="companies_iys_status_check",
        ),
        CheckConstraint(
            "NOT send_eligibility OR iys_status IN ('REGISTERED', 'EXEMPT')",
            name="chk_send_eligibility_iys",
        ),
        CheckConstraint(
            "kvkk_basis_type IS NULL OR kvkk_basis_type IN ('EXPLICIT_CONSENT', 'LEGITIMATE_INTEREST_DOCUMENTED', 'CONTRACT_PRELIMINARY', 'PUBLIC_CORPORATE_CONTACT', 'UNSPECIFIED')",
            name="companies_kvkk_basis_type_check",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    sector: Mapped[str] = mapped_column(String(100), nullable=False)
    company_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    website: Mapped[str | None] = mapped_column(String(255), nullable=True)
    email_address: Mapped[str] = mapped_column(
        String(255), nullable=False, unique=True, index=True
    )
    email_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    target_service: Mapped[str | None] = mapped_column(String(150), nullable=True)
    data_source: Mapped[str | None] = mapped_column(String(150), nullable=True)
    iys_status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="UNVERIFIED"
    )
    kvkk_legal_basis: Mapped[str | None] = mapped_column(String(150), nullable=True)
    kvkk_basis_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    etk_exemption_verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    is_test: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, index=True
    )
    send_eligibility: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, index=True
    )
    opted_out_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    outbound_emails: Mapped[list["OutboundEmail"]] = relationship(
        back_populates="company", cascade="all, delete-orphan"
    )
    inbound_replies: Mapped[list["InboundReply"]] = relationship(
        back_populates="company"
    )


class SuppressionEntry(Base):
    """Merkezi ret / engelleme (suppression) listesi."""

    __tablename__ = "suppression_list"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    email_address: Mapped[str] = mapped_column(
        String(255), nullable=False, unique=True, index=True
    )
    company_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True
    )
    reason: Mapped[str] = mapped_column(String(100), nullable=False, default="OPT_OUT")
    source: Mapped[str] = mapped_column(String(100), nullable=False, default="SYSTEM")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class CampaignTemplate(Base):
    """Sektörel kampanya şablonları tablosu."""

    __tablename__ = "campaign_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    sector_key: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    target_service: Mapped[str] = mapped_column(String(150), nullable=False)
    subject_template: Mapped[str] = mapped_column(Text, nullable=False)
    body_template: Mapped[str] = mapped_column(Text, nullable=False)
    reference_highlights: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    outbound_emails: Mapped[list["OutboundEmail"]] = relationship(
        back_populates="template"
    )


class OutboundEmail(Base):
    """Giden e-posta kuyruğu ve gönderim kayıtları."""

    __tablename__ = "outbound_emails"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'QUEUED', 'PROCESSING', 'SENT', 'FAILED', 'UNCERTAIN', 'CANCELLED')",
            name="outbound_emails_status_check",
        ),
        CheckConstraint(
            "delivery_mode IN ('REAL_SMTP', 'SIMULATED')",
            name="outbound_emails_delivery_mode_check",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    company_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    template_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("campaign_templates.id", ondelete="SET NULL"), nullable=True
    )
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    body_rendered: Mapped[str] = mapped_column(Text, nullable=False)
    message_id: Mapped[str] = mapped_column(
        String(255), nullable=False, unique=True, index=True
    )
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="PENDING", index=True
    )
    error_log: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    scheduled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    processing_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    processing_finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    worker_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    idempotency_key: Mapped[str | None] = mapped_column(
        String(255), nullable=True, unique=True
    )
    sender_account: Mapped[str] = mapped_column(
        String(255), nullable=False, default="info@bogazicisu.com"
    )
    delivery_mode: Mapped[str] = mapped_column(
        String(30), nullable=False, default="REAL_SMTP"
    )
    is_test: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    template_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)

    company: Mapped["Company"] = relationship(back_populates="outbound_emails")
    template: Mapped["CampaignTemplate | None"] = relationship(
        back_populates="outbound_emails"
    )
    inbound_replies: Mapped[list["InboundReply"]] = relationship(
        back_populates="outbound_email"
    )


class InboundReply(Base):
    """Gelen yanıt havuzu ve Message-ID thread eşleştirme tablosu."""

    __tablename__ = "inbound_replies"
    __table_args__ = (
        CheckConstraint(
            "sales_status IN ('NEW', 'WAITING_MANUAL_REPLY', 'IN_REVIEW', 'REPLIED', 'RESPONDED', 'PROPOSAL_SENT', 'CALLED', 'CLOSED', 'IGNORED')",
            name="inbound_replies_sales_status_check",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    company_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True
    )
    outbound_email_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("outbound_emails.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    sender_email: Mapped[str] = mapped_column(String(255), nullable=False)
    subject: Mapped[str | None] = mapped_column(Text, nullable=True)
    body_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    in_reply_to: Mapped[str | None] = mapped_column(
        String(255), nullable=True, index=True
    )
    references_header: Mapped[str | None] = mapped_column(Text, nullable=True)
    external_message_id: Mapped[str | None] = mapped_column(
        String(255), nullable=True, unique=True
    )
    imap_uid: Mapped[str | None] = mapped_column(String(100), nullable=True)
    dedup_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True, unique=True
    )
    is_test: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    classification: Mapped[str | None] = mapped_column(
        String(50), nullable=True, default="UNCLASSIFIED"
    )
    sales_status: Mapped[str] = mapped_column(
        String(50), nullable=False, default="NEW", index=True
    )
    assigned_to: Mapped[str | None] = mapped_column(String(100), nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    company: Mapped["Company | None"] = relationship(back_populates="inbound_replies")
    outbound_email: Mapped["OutboundEmail | None"] = relationship(
        back_populates="inbound_replies"
    )
    manual_responses: Mapped[list["ManualResponse"]] = relationship(
        back_populates="inbound_reply", cascade="all, delete-orphan"
    )


class ManualResponse(Base):
    """İnsan onaylı (Human-in-the-Loop) manuel satış yanıtları tablosu."""

    __tablename__ = "manual_responses"
    __table_args__ = (
        CheckConstraint(
            "delivery_mode IN ('REAL_SMTP', 'SIMULATED')",
            name="manual_responses_delivery_mode_check",
        ),
        CheckConstraint(
            "status IN ('PROCESSING', 'SENT', 'FAILED', 'UNCERTAIN')",
            name="manual_responses_status_check",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    inbound_reply_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("inbound_replies.id", ondelete="CASCADE"), nullable=False
    )
    responder_name: Mapped[str] = mapped_column(String(150), nullable=False)
    response_subject: Mapped[str] = mapped_column(Text, nullable=False)
    response_body: Mapped[str] = mapped_column(Text, nullable=False)
    sent_message_id: Mapped[str | None] = mapped_column(
        String(255), nullable=True, unique=True
    )
    sender_account: Mapped[str] = mapped_column(
        String(255), nullable=False, default="info@bogazicisu.com"
    )
    delivery_mode: Mapped[str] = mapped_column(
        String(30), nullable=False, default="REAL_SMTP"
    )
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="SENT", index=True
    )
    processing_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    processing_finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    error_log: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    template_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    inbound_reply: Mapped["InboundReply"] = relationship(
        back_populates="manual_responses"
    )


class User(Base):
    """Panel kullanıcıları ve rol tabanlı yetkilendirme tablosu."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "role IN ('ADMIN', 'SALES', 'VIEWER')",
            name="users_role_check",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    username: Mapped[str] = mapped_column(
        String(100), nullable=False, unique=True, index=True
    )
    full_name: Mapped[str] = mapped_column(String(150), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(30), nullable=False, default="SALES")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AuditLog(Base):
    """İşlem bazlı güvenlik ve mevzuat denetim kayıtları."""

    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    actor_username: Mapped[str] = mapped_column(String(100), nullable=False)
    actor_role: Mapped[str | None] = mapped_column(String(30), nullable=True)
    action: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    resource_type: Mapped[str] = mapped_column(String(100), nullable=False)
    resource_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    details: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )


class QueueRuntimeState(Base):
    """Merkezi gönderim aralığı ve günlük kota kilit tablosu (tek satır id=1)."""

    __tablename__ = "queue_runtime_state"
    __table_args__ = (
        CheckConstraint("id = 1", name="queue_runtime_state_singleton_check"),
        CheckConstraint(
            "daily_limit >= 1 AND daily_limit <= 40",
            name="queue_runtime_state_daily_limit_check",
        ),
        CheckConstraint(
            "hourly_limit >= 1 AND hourly_limit <= 100",
            name="queue_runtime_state_hourly_limit_check",
        ),
        CheckConstraint(
            "five_min_limit >= 1 AND five_min_limit <= 10",
            name="queue_runtime_state_five_min_limit_check",
        ),
        CheckConstraint(
            "one_min_identical_limit >= 1 AND one_min_identical_limit <= 20",
            name="queue_runtime_state_one_min_identical_limit_check",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    sender_account: Mapped[str] = mapped_column(
        String(255), nullable=False, default="info@bogazicisu.com"
    )
    last_dispatch_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_allowed_dispatch_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    daily_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=40)
    hourly_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    five_min_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    one_min_identical_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=20)
    min_delay_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=240)
    max_delay_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=480)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
