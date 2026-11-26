from datetime import datetime

from sqlalchemy import (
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
    send_eligibility: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    outbound_emails: Mapped[list["OutboundEmail"]] = relationship(
        back_populates="company", cascade="all, delete-orphan"
    )
    inbound_replies: Mapped[list["InboundReply"]] = relationship(
        back_populates="company"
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
            "status IN ('PENDING', 'QUEUED', 'SENT', 'FAILED', 'CANCELLED')",
            name="outbound_emails_status_check",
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
    scheduled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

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
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    inbound_reply: Mapped["InboundReply"] = relationship(
        back_populates="manual_responses"
    )
