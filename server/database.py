"""
database.py - SQLAlchemy SQLite models for the Vortex Chat Application.

Multi-tenant, company-scoped architecture. Every resource (User, Channel,
Message, etc.) belongs to exactly one Company. No cross-company data access
is possible via the helper layer.

Role hierarchy:
  lead_admin   - One per company (creator). Bypasses all channel restrictions.
  channel_admin - Manages specific channels listed in admin_channel_ids.
  member        - Standard user.
"""

import json
import os
import secrets
from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import (
    Integer, String, Text, Boolean, DateTime,
    ForeignKey, UniqueConstraint, create_engine, event,
)
from sqlalchemy.orm import (
    DeclarativeBase, Mapped, mapped_column, relationship,
    sessionmaker, Session,
)
from sqlalchemy.sql import func

# ---------------------------------------------------------------------------
# Database path
# ---------------------------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, "database", "chat.db")
DATABASE_URL = f"sqlite:///{DB_PATH}"


# ---------------------------------------------------------------------------
# Base class
# ---------------------------------------------------------------------------
class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

class Company(Base):
    """Represents an organization workspace."""

    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    company_code: Mapped[str] = mapped_column(
        String(4), unique=True, nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # Set after user creation to avoid circular dependency at insert time
    lead_admin_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL", use_alter=True, name="fk_company_lead_admin"),
        nullable=True,
    )

    # Relationships — channels are owned by the company
    channels: Mapped[List["Channel"]] = relationship(
        "Channel",
        foreign_keys="[Channel.company_id]",
        back_populates="company",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<Company id={self.id} name={self.company_name!r} code={self.company_code!r}>"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "company_name": self.company_name,
            "company_code": self.company_code,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "lead_admin_id": self.lead_admin_id,
        }


class User(Base):
    """Represents a registered chat user, scoped to a company."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    company_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    username: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, index=True
    )
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    email: Mapped[Optional[str]] = mapped_column(String(255), unique=True, nullable=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    avatar_color: Mapped[str] = mapped_column(String(16), default="#7C5CBF", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="online", nullable=False)
    # online | away | dnd | offline
    role: Mapped[str] = mapped_column(String(32), default="member", nullable=False)
    # lead_admin | channel_admin | member
    admin_channel_ids: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    # JSON list of channel IDs this channel_admin manages
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_seen: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    # Simplified Auth / Admin Approval Flow fields
    department: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    job_title: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    rejection_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    # Email Verification & 2FA Fields
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    verification_token: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    two_factor_method: Mapped[str] = mapped_column(String(32), default="email", nullable=False)
    # email | totp | none
    two_factor_secret: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    otp_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    otp_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    otp_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Relationships
    company: Mapped["Company"] = relationship(
        "Company", foreign_keys=[company_id], lazy="select"
    )
    messages: Mapped[List["Message"]] = relationship(
        "Message", back_populates="author", cascade="all, delete-orphan"
    )
    memberships: Mapped[List["ChannelMember"]] = relationship(
        "ChannelMember", back_populates="user", cascade="all, delete-orphan"
    )
    reactions: Mapped[List["Reaction"]] = relationship(
        "Reaction", back_populates="user", cascade="all, delete-orphan"
    )
    join_requests: Mapped[List["JoinRequest"]] = relationship(
        "JoinRequest",
        foreign_keys="[JoinRequest.user_id]",
        back_populates="user",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<User id={self.id} username={self.username!r}>"

    # -- admin_channel_ids helpers --

    def get_admin_channel_ids(self) -> List[int]:
        """Return admin_channel_ids as a Python list."""
        try:
            return json.loads(self.admin_channel_ids or "[]")
        except (json.JSONDecodeError, TypeError):
            return []

    def set_admin_channel_ids(self, ids: List[int]) -> None:
        self.admin_channel_ids = json.dumps(ids)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "company_id": self.company_id,
            "username": self.username,
            "display_name": self.display_name,
            "email": self.email,
            "avatar_color": self.avatar_color,
            "status": self.status,
            "role": self.role,
            "admin_channel_ids": self.get_admin_channel_ids(),
            "is_active": self.is_active,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "last_seen": self.last_seen.isoformat() if self.last_seen else None,
            "email_verified": self.email_verified,
            "two_factor_method": self.two_factor_method,
            "department": self.department,
            "job_title": self.job_title,
            "rejection_reason": self.rejection_reason,
        }


class Channel(Base):
    """Represents a chat channel (public, restricted, private, or DM), scoped to a company."""

    __tablename__ = "channels"
    __table_args__ = (
        # Channel names must be unique within a company
        UniqueConstraint("company_id", "name", name="uq_channel_company_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    company_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_private: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_dm: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_by: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    topic: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    visibility: Mapped[str] = mapped_column(String(32), default="public", nullable=False)
    # public | restricted

    # Relationships
    company: Mapped["Company"] = relationship(
        "Company", foreign_keys=[company_id], back_populates="channels"
    )
    messages: Mapped[List["Message"]] = relationship(
        "Message", back_populates="channel", cascade="all, delete-orphan"
    )
    members: Mapped[List["ChannelMember"]] = relationship(
        "ChannelMember", back_populates="channel", cascade="all, delete-orphan"
    )
    creator: Mapped[Optional["User"]] = relationship(
        "User", foreign_keys=[created_by], lazy="joined"
    )
    join_requests: Mapped[List["JoinRequest"]] = relationship(
        "JoinRequest", back_populates="channel", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<Channel id={self.id} name={self.name!r}>"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "company_id": self.company_id,
            "name": self.name,
            "description": self.description,
            "is_private": self.is_private,
            "is_dm": self.is_dm,
            "created_by": self.created_by,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "topic": self.topic,
            "visibility": self.visibility,
        }


class Message(Base):
    """Represents a single chat message in a channel."""

    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    channel_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("channels.id", ondelete="CASCADE"), nullable=False, index=True
    )
    author_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    message_type: Mapped[str] = mapped_column(String(32), default="text", nullable=False)
    is_edited: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    reply_to_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("messages.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    updated_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), onupdate=func.now(), nullable=True
    )

    # Relationships
    channel: Mapped["Channel"] = relationship("Channel", back_populates="messages")
    author: Mapped["User"] = relationship("User", back_populates="messages")
    reply_to: Mapped[Optional["Message"]] = relationship(
        "Message", remote_side="Message.id", foreign_keys=[reply_to_id]
    )
    reactions: Mapped[List["Reaction"]] = relationship(
        "Reaction", back_populates="message", cascade="all, delete-orphan"
    )
    attachments: Mapped[List["Attachment"]] = relationship(
        "Attachment", back_populates="message", cascade="all, delete-orphan"
    )
    location_share: Mapped[Optional["LocationShare"]] = relationship(
        "LocationShare", back_populates="message", cascade="all, delete-orphan", uselist=False
    )

    def __repr__(self) -> str:
        return f"<Message id={self.id} channel_id={self.channel_id} author_id={self.author_id}>"

    def to_dict(self) -> dict:
        reaction_map: dict = {}
        for r in (self.reactions or []):
            if r.emoji not in reaction_map:
                reaction_map[r.emoji] = {"emoji": r.emoji, "count": 0, "user_ids": []}
            reaction_map[r.emoji]["count"] += 1
            reaction_map[r.emoji]["user_ids"].append(r.user_id)

        reply_preview = None
        if self.reply_to:
            reply_preview = {
                "id": self.reply_to.id,
                "author_username": self.reply_to.author.username if self.reply_to.author else None,
                "author_display_name": self.reply_to.author.display_name if self.reply_to.author else None,
                "content": self.reply_to.content if not self.reply_to.is_deleted else "[Message deleted]",
                "message_type": self.reply_to.message_type,
            }

        return {
            "id": self.id,
            "channel_id": self.channel_id,
            "author_id": self.author_id,
            "author_username": self.author.username if self.author else None,
            "author_display_name": self.author.display_name if self.author else None,
            "author_avatar_color": self.author.avatar_color if self.author else "#7C5CBF",
            "author_role": self.author.role if self.author else "member",
            "content": self.content if not self.is_deleted else "[Message deleted]",
            "message_type": self.message_type,
            "is_edited": self.is_edited,
            "is_deleted": self.is_deleted,
            "reply_to_id": self.reply_to_id,
            "reply_to_message": reply_preview,
            "reactions": list(reaction_map.values()),
            "attachments": [att.to_dict() for att in (self.attachments or [])],
            "location_share": self.location_share.to_dict() if self.location_share else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class Attachment(Base):
    """Represents a file attachment uploaded for a message."""

    __tablename__ = "attachments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    message_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("messages.id", ondelete="CASCADE"), nullable=True, index=True
    )
    file_path: Mapped[str] = mapped_column(String(512), nullable=False)
    file_type: Mapped[str] = mapped_column(String(128), nullable=False)
    file_size: Mapped[int] = mapped_column(Integer, nullable=False)
    uploaded_by: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    # Relationships
    message: Mapped[Optional["Message"]] = relationship("Message", back_populates="attachments")
    uploader: Mapped["User"] = relationship("User")

    def __repr__(self) -> str:
        return f"<Attachment id={self.id} file_path={self.file_path!r}>"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "message_id": self.message_id,
            "file_path": self.file_path,
            "file_type": self.file_type,
            "file_size": self.file_size,
            "uploaded_by": self.uploaded_by,
            "file_name": os.path.basename(self.file_path),
        }



class ChannelMember(Base):
    """Join table tracking which users are members of which channels, with roles and statuses."""

    __tablename__ = "channel_members"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    company_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    channel_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("channels.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(32), default="member", nullable=False)
    # admin | member
    status: Mapped[str] = mapped_column(String(32), default="approved", nullable=False)
    # approved | pending | rejected
    joined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_read_message_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    # Relationships
    channel: Mapped["Channel"] = relationship("Channel", back_populates="members")
    user: Mapped["User"] = relationship("User", back_populates="memberships")

    def __repr__(self) -> str:
        return f"<ChannelMember channel_id={self.channel_id} user_id={self.user_id}>"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "company_id": self.company_id,
            "channel_id": self.channel_id,
            "user_id": self.user_id,
            "role": self.role,
            "status": self.status,
            "last_read_message_id": self.last_read_message_id,
            "joined_at": self.joined_at.isoformat() if self.joined_at else None,
        }


class Reaction(Base):
    """Represents an emoji reaction on a message."""

    __tablename__ = "reactions"
    __table_args__ = (
        UniqueConstraint("message_id", "user_id", "emoji", name="uq_reaction"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    message_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("messages.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    emoji: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    # Relationships
    message: Mapped["Message"] = relationship("Message", back_populates="reactions")
    user: Mapped["User"] = relationship("User", back_populates="reactions")

    def __repr__(self) -> str:
        return f"<Reaction message_id={self.message_id} user_id={self.user_id} emoji={self.emoji!r}>"


class JoinRequest(Base):
    """Represents a request to join or access a restricted channel."""

    __tablename__ = "join_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    company_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    channel_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("channels.id", ondelete="CASCADE"), nullable=False, index=True
    )
    request_type: Mapped[str] = mapped_column(String(32), nullable=False)
    # join | message_access
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    # pending | approved | rejected
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    reviewed_by: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    # Relationships
    user: Mapped["User"] = relationship(
        "User", foreign_keys=[user_id], back_populates="join_requests"
    )
    channel: Mapped["Channel"] = relationship("Channel", back_populates="join_requests")
    reviewer: Mapped[Optional["User"]] = relationship("User", foreign_keys=[reviewed_by])

    def __repr__(self) -> str:
        return f"<JoinRequest id={self.id} user_id={self.user_id} channel_id={self.channel_id}>"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "company_id": self.company_id,
            "user_id": self.user_id,
            "username": self.user.username if self.user else None,
            "display_name": self.user.display_name if self.user else None,
            "channel_id": self.channel_id,
            "channel_name": self.channel.name if self.channel else None,
            "request_type": self.request_type,
            "status": self.status,
            "requested_at": self.requested_at.isoformat() if self.requested_at else None,
            "reviewed_by": self.reviewed_by,
            "reviewed_at": self.reviewed_at.isoformat() if self.reviewed_at else None,
        }


class SecurityLog(Base):
    """Audit log for security, membership, and role actions."""

    __tablename__ = "security_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    company_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True, index=True
    )
    actor_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    # join | leave | approve | reject | delete_message | message_blocked |
    # promote_channel_admin | demote_to_member | remove_from_company |
    # code_regenerated
    target_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"<SecurityLog id={self.id} action={self.action!r}>"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "company_id": self.company_id,
            "actor_id": self.actor_id,
            "user_id": self.user_id,
            "action": self.action,
            "target_id": self.target_id,
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
        }


class LocationShare(Base):
    """Represents a live location share associated with a message."""

    __tablename__ = "location_shares"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    message_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("messages.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    latitude: Mapped[float] = mapped_column(nullable=False)
    longitude: Mapped[float] = mapped_column(nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Relationships
    message: Mapped["Message"] = relationship("Message", back_populates="location_share")
    user: Mapped["User"] = relationship("User")

    def __repr__(self) -> str:
        return f"<LocationShare id={self.id} message_id={self.message_id} user_id={self.user_id} active={self.is_active}>"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "message_id": self.message_id,
            "user_id": self.user_id,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "is_active": self.is_active,
        }


# ---------------------------------------------------------------------------
# Engine & Session factory
# ---------------------------------------------------------------------------

def create_db_engine(echo: bool = False):
    """Create and configure the SQLite engine with WAL mode."""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    engine = create_engine(
        DATABASE_URL,
        echo=echo,
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()

    return engine


def init_database(engine=None) -> tuple:
    """Initialize the database: create engine and all tables."""
    if engine is None:
        engine = create_db_engine()

    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return engine, SessionLocal


def get_session(SessionLocal) -> Session:
    """Return a new database session."""
    return SessionLocal()


# ---------------------------------------------------------------------------
# Company helpers
# ---------------------------------------------------------------------------

def _generate_unique_code(session: Session) -> str:
    """Generate a cryptographically random 4-digit code, guaranteed unique."""
    for _ in range(200):
        code = "".join(secrets.choice("0123456789") for _ in range(4))
        if not session.query(Company).filter_by(company_code=code).first():
            return code
    raise RuntimeError("Could not generate a unique 4-digit company code.")


def create_company(session: Session, company_name: str, company_code: Optional[str] = None) -> tuple:
    """Create a new company with a unique cryptographically random 4-digit code.

    Returns:
        (Company, code_str) — the Company is flushed but not committed.
        Caller must commit after setting lead_admin_id.
    """
    if company_code:
        code = company_code.strip()
    else:
        code = _generate_unique_code(session)
    company = Company(company_name=company_name, company_code=code)
    session.add(company)
    session.flush()  # Assign ID without committing
    return company, code


def get_company_by_code(session: Session, code: str) -> Optional[Company]:
    """Look up a company by its 4-digit join code."""
    return session.query(Company).filter_by(company_code=code.strip()).first()


def regenerate_company_code(session: Session, company_id: int) -> Optional[str]:
    """Generate and assign a new unique code for a company. Invalidates the old one."""
    company = session.get(Company, company_id)
    if not company:
        return None
    new_code = _generate_unique_code(session)
    company.company_code = new_code
    session.commit()
    return new_code


# ---------------------------------------------------------------------------
# User helpers
# ---------------------------------------------------------------------------

def get_user_by_username(session: Session, username: str) -> Optional[User]:
    """Look up an active user by username (case-insensitive)."""
    return session.query(User).filter_by(username=username.lower(), is_active=True).first()


def create_user(
    session: Session,
    company_id: int,
    username: str,
    display_name: str,
    password_hash: str,
    email: Optional[str] = None,
    avatar_color: str = "#7C5CBF",
    role: str = "member",
    admin_channel_ids: Optional[List[int]] = None,
    email_verified: bool = False,
    verification_token: Optional[str] = None,
    two_factor_method: str = "email",
) -> User:
    """Create and persist a new user."""
    user = User(
        company_id=company_id,
        username=username.lower(),
        display_name=display_name,
        password_hash=password_hash,
        email=email,
        avatar_color=avatar_color,
        role=role,
        admin_channel_ids=json.dumps(admin_channel_ids or []),
        email_verified=email_verified,
        verification_token=verification_token,
        two_factor_method=two_factor_method,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


def get_company_users(session: Session, company_id: int) -> List[User]:
    """Return all users in a company (including deactivated, for org management)."""
    return (
        session.query(User)
        .filter_by(company_id=company_id)
        .order_by(User.role, User.display_name)
        .all()
    )


def soft_delete_user(
    session: Session, user_id: int, actor_id: int, company_id: int
) -> Optional[User]:
    """Soft-delete (deactivate) a user. Preserves all message history."""
    user = session.get(User, user_id)
    if not user or user.company_id != company_id:
        return None
    if user.role == "lead_admin":
        return None  # Cannot deactivate the lead admin
    user.is_active = False
    user.status = "offline"
    _log(session, company_id, actor_id, user_id, "remove_from_company", user_id)
    session.commit()
    return user


def promote_to_channel_admin(
    session: Session,
    user_id: int,
    channel_ids: List[int],
    actor_id: int,
    company_id: int,
) -> Optional[User]:
    """Promote a member to channel_admin and assign them to specific channels."""
    user = session.get(User, user_id)
    if not user or user.company_id != company_id or user.role == "lead_admin":
        return None
    user.role = "channel_admin"
    user.set_admin_channel_ids(channel_ids)
    _log(session, company_id, actor_id, user_id, "promote_channel_admin", user_id)
    session.commit()
    session.refresh(user)
    return user


def demote_to_member(
    session: Session, user_id: int, actor_id: int, company_id: int
) -> Optional[User]:
    """Demote a channel_admin back to member, clearing all channel assignments."""
    user = session.get(User, user_id)
    if not user or user.company_id != company_id or user.role == "lead_admin":
        return None
    user.role = "member"
    user.set_admin_channel_ids([])
    _log(session, company_id, actor_id, user_id, "demote_to_member", user_id)
    session.commit()
    session.refresh(user)
    return user


# ---------------------------------------------------------------------------
# Channel helpers (company-scoped)
# ---------------------------------------------------------------------------

def seed_company_channels(session: Session, company_id: int) -> None:
    """Insert the 5 default channels for a newly created company workspace."""
    defaults = [
        {"name": "general", "description": "Company-wide announcements and discussions", "visibility": "public"},
        {"name": "random", "description": "Non-work banter and shenanigans", "visibility": "public"},
        {"name": "engineering", "description": "Engineering team discussions", "visibility": "public"},
        {"name": "design", "description": "Design team workspace", "visibility": "restricted"},
        {"name": "marketing", "description": "Marketing campaigns and ideas", "visibility": "restricted"},
    ]
    for ch in defaults:
        exists = session.query(Channel).filter_by(
            name=ch["name"], company_id=company_id
        ).first()
        if not exists:
            channel = Channel(
                company_id=company_id,
                name=ch["name"],
                description=ch["description"],
                visibility=ch["visibility"],
            )
            session.add(channel)
    session.commit()


def get_visible_channels(
    session: Session, user_id: int, company_id: int
) -> List[Channel]:
    """Return all channels visible to a user within their company.
    Includes: all public/restricted channels + private channels they are approved members of.
    """
    non_private = session.query(Channel).filter(
        Channel.company_id == company_id,
        Channel.is_dm == False,
        Channel.is_private == False,
    )
    private_member = (
        session.query(Channel)
        .join(ChannelMember, ChannelMember.channel_id == Channel.id)
        .filter(
            Channel.company_id == company_id,
            Channel.is_dm == False,
            Channel.is_private == True,
            ChannelMember.user_id == user_id,
            ChannelMember.status == "approved",
        )
    )
    return non_private.union(private_member).order_by(Channel.name).all()


def get_all_channels(session: Session, company_id: int) -> List[Channel]:
    """Return all non-DM channels for a company, sorted alphabetically."""
    return (
        session.query(Channel)
        .filter(Channel.company_id == company_id, Channel.is_dm == False)
        .order_by(Channel.name)
        .all()
    )


def get_channel_messages(
    session: Session, channel_id: int, limit: int = 100
) -> List[Message]:
    """Fetch the most recent messages for a channel, ordered oldest-first."""
    return (
        session.query(Message)
        .filter(Message.channel_id == channel_id, Message.is_deleted == False)
        .order_by(Message.created_at.desc())
        .limit(limit)
        .all()[::-1]
    )


def get_channel_members_info(session: Session, channel_id: int) -> List[dict]:
    """Return detailed info of all members in a channel (including inactive for admin view)."""
    members = (
        session.query(ChannelMember)
        .filter(ChannelMember.channel_id == channel_id)
        .all()
    )
    result = []
    for mem in members:
        user = session.get(User, mem.user_id)
        if user:
            info = user.to_dict()
            info["channel_role"] = mem.role
            info["channel_status"] = mem.status
            result.append(info)
    return result


def save_message(
    session: Session,
    channel_id: int,
    author_id: int,
    content: str,
    message_type: str = "text",
    reply_to_id: Optional[int] = None,
) -> Message:
    """Persist a new message and return it."""
    msg = Message(
        channel_id=channel_id,
        author_id=author_id,
        content=content,
        message_type=message_type,
        reply_to_id=reply_to_id,
    )
    session.add(msg)
    session.commit()
    session.refresh(msg)
    return msg


# ---------------------------------------------------------------------------
# DM helpers
# ---------------------------------------------------------------------------

def get_or_create_dm_channel(
    session: Session, user1_id: int, user2_id: int, company_id: int
) -> Channel:
    """Find or create a DM channel between two users in the same company."""
    low, high = sorted([user1_id, user2_id])
    dm_name = f"dm-{low}-{high}"

    channel = session.query(Channel).filter_by(
        name=dm_name, is_dm=True, company_id=company_id
    ).first()
    if channel:
        return channel

    channel = Channel(
        name=dm_name, is_dm=True, is_private=True, company_id=company_id
    )
    session.add(channel)
    session.flush()

    for uid in [low, high]:
        mem = ChannelMember(
            channel_id=channel.id, user_id=uid, company_id=company_id,
            role="member", status="approved"
        )
        session.add(mem)

    session.commit()
    session.refresh(channel)
    return channel


def get_user_dm_channels(
    session: Session, user_id: int, company_id: int
) -> List[dict]:
    """Return all DM channels for a user, with the other participant's info."""
    dm_channels = (
        session.query(Channel)
        .join(ChannelMember, ChannelMember.channel_id == Channel.id)
        .filter(
            Channel.is_dm == True,
            Channel.company_id == company_id,
            ChannelMember.user_id == user_id,
        )
        .all()
    )

    result = []
    for ch in dm_channels:
        other_member = (
            session.query(ChannelMember)
            .filter(
                ChannelMember.channel_id == ch.id,
                ChannelMember.user_id != user_id,
            )
            .first()
        )
        if other_member:
            other_user = session.get(User, other_member.user_id)
            if other_user:
                ch_dict = ch.to_dict()
                ch_dict["dm_user"] = other_user.to_dict()
                result.append(ch_dict)

    return result


def get_dm_eligible_users(session: Session, user_id: int, company_id: int) -> List[User]:
    """Return all users eligible for Direct Messages with user_id.
    - lead_admin and channel_admin can DM anyone in the company (except themselves).
    - member can DM:
      1. channel_admin(s) of channels they belong to (approved)
      2. other approved members who share at least one channel with them (approved for both)
    """
    user = session.get(User, user_id)
    if not user or not user.is_active:
        return []

    # Lead Admin and Channel Admin can DM anyone in the company (except themselves)
    if user.role in ("lead_admin", "channel_admin"):
        return (
            session.query(User)
            .filter(
                User.company_id == company_id,
                User.id != user_id,
                User.is_active == True
            )
            .order_by(User.display_name)
            .all()
        )

    # Standard member boundaries
    # Find all channel IDs where the user is an approved member
    user_channel_ids = [
        m.channel_id for m in session.query(ChannelMember)
        .filter_by(user_id=user_id, status="approved")
        .all()
    ]

    if not user_channel_ids:
        return []

    # Fetch all active company users (excluding self)
    all_users = (
        session.query(User)
        .filter(
            User.company_id == company_id,
            User.id != user_id,
            User.is_active == True
        )
        .all()
    )

    # Fetch all approved member IDs who share at least one channel
    shared_members = (
        session.query(ChannelMember)
        .filter(
            ChannelMember.channel_id.in_(user_channel_ids),
            ChannelMember.status == "approved",
            ChannelMember.user_id != user_id
        )
        .all()
    )
    shared_user_ids = {m.user_id for m in shared_members}

    eligible_users = []
    for u in all_users:
        # 1. Any user who is an approved member in a shared channel
        if u.id in shared_user_ids:
            eligible_users.append(u)
            continue
        
        # 2. Any channel_admin of a channel the user belongs to
        if u.role == "channel_admin":
            admin_cids = u.get_admin_channel_ids()
            if any(cid in user_channel_ids for cid in admin_cids):
                eligible_users.append(u)
                continue

    # Sort by display name
    eligible_users.sort(key=lambda x: x.display_name.lower())
    return eligible_users


# ---------------------------------------------------------------------------
# Search helper
# ---------------------------------------------------------------------------

def search_messages(
    session: Session, channel_id: int, query: str, limit: int = 50
) -> List[Message]:
    """Search messages in a channel by content (case-insensitive LIKE)."""
    pattern = f"%{query}%"
    return (
        session.query(Message)
        .filter(
            Message.channel_id == channel_id,
            Message.is_deleted == False,
            Message.content.ilike(pattern),
        )
        .order_by(Message.created_at.desc())
        .limit(limit)
        .all()[::-1]
    )


# ---------------------------------------------------------------------------
# Permission helpers
# ---------------------------------------------------------------------------

def check_permission(session: Session, user_id: int, channel_id: int) -> str:
    """Return the user's effective permission level for a channel.

    Returns: 'admin' | 'member' | 'viewer' | 'none'

    Role rules:
    - lead_admin  → always 'admin' for all company channels
    - channel_admin → 'admin' for channels in admin_channel_ids, else member/viewer by membership
    - member → standard membership-based access
    - Cross-company: always 'none'
    """
    user = session.get(User, user_id)
    channel = session.get(Channel, channel_id)
    if not user or not channel or not user.is_active:
        return "none"

    # Strict cross-company guard
    if user.company_id != channel.company_id:
        return "none"

    # Lead admin has unrestricted access to all company channels
    if user.role == "lead_admin":
        return "admin"

    # DM channels: only approved participants
    if channel.is_dm:
        member = session.query(ChannelMember).filter_by(
            user_id=user_id, channel_id=channel_id
        ).first()
        if member and member.status == "approved":
            return member.role
        return "none"

    # Channel admin: admin role for their assigned channels
    if user.role == "channel_admin":
        admin_cids = user.get_admin_channel_ids()
        if channel_id in admin_cids:
            return "admin"
        # Can still participate in other channels based on membership
        member = session.query(ChannelMember).filter_by(
            user_id=user_id, channel_id=channel_id
        ).first()
        if member and member.status == "approved":
            return member.role
        if not channel.is_private and channel.visibility in ("public", "restricted"):
            return "viewer"
        return "none"

    # Standard member: check ChannelMember record
    member = session.query(ChannelMember).filter_by(
        user_id=user_id, channel_id=channel_id
    ).first()
    if member and member.status == "approved":
        return member.role

    # Non-private channels allow viewing
    if not channel.is_private and channel.visibility in ("public", "restricted"):
        return "viewer"

    return "none"


def request_join(
    session: Session, user_id: int, channel_id: int, request_type: str = "join"
) -> "JoinRequest":
    """Submit a request to join or access a restricted channel."""
    channel = session.get(Channel, channel_id)
    company_id = channel.company_id if channel else None

    existing = session.query(JoinRequest).filter_by(
        user_id=user_id, channel_id=channel_id, status="pending"
    ).first()
    if existing:
        return existing

    req = JoinRequest(
        user_id=user_id,
        channel_id=channel_id,
        company_id=company_id,
        request_type=request_type,
        status="pending",
    )
    session.add(req)
    session.flush()

    member = session.query(ChannelMember).filter_by(
        user_id=user_id, channel_id=channel_id
    ).first()
    if not member:
        member = ChannelMember(
            user_id=user_id, channel_id=channel_id, company_id=company_id,
            role="member", status="pending"
        )
        session.add(member)
    else:
        member.status = "pending"

    _log(session, company_id, user_id, user_id, "join_request", channel_id)
    session.commit()
    return req


def approve_request(
    session: Session, request_id: int, reviewer_id: int
) -> Optional["JoinRequest"]:
    """Approve a pending join request."""
    req = session.get(JoinRequest, request_id)
    if not req:
        return None

    req.status = "approved"
    req.reviewed_by = reviewer_id
    req.reviewed_at = datetime.now(timezone.utc)

    member = session.query(ChannelMember).filter_by(
        user_id=req.user_id, channel_id=req.channel_id
    ).first()
    if not member:
        member = ChannelMember(
            user_id=req.user_id, channel_id=req.channel_id,
            company_id=req.company_id, role="member", status="approved"
        )
        session.add(member)
    else:
        member.status = "approved"

    _log(session, req.company_id, reviewer_id, req.user_id, "approve", req.user_id)
    session.commit()
    return req


def reject_request(
    session: Session, request_id: int, reviewer_id: int
) -> Optional["JoinRequest"]:
    """Reject a pending join request."""
    req = session.get(JoinRequest, request_id)
    if not req:
        return None

    req.status = "rejected"
    req.reviewed_by = reviewer_id
    req.reviewed_at = datetime.now(timezone.utc)

    member = session.query(ChannelMember).filter_by(
        user_id=req.user_id, channel_id=req.channel_id
    ).first()
    if member:
        member.status = "rejected"

    _log(session, req.company_id, reviewer_id, req.user_id, "reject", req.user_id)
    session.commit()
    return req


def get_pending_requests(
    session: Session, company_id: int, channel_id: Optional[int] = None
) -> List["JoinRequest"]:
    """Return all pending join requests for a company (optionally filtered by channel)."""
    query = session.query(JoinRequest).filter(
        JoinRequest.status == "pending",
        JoinRequest.company_id == company_id,
    )
    if channel_id is not None:
        query = query.filter(JoinRequest.channel_id == channel_id)
    return query.order_by(JoinRequest.requested_at.desc()).all()


# ---------------------------------------------------------------------------
# Unread tracking helper
# ---------------------------------------------------------------------------

def get_unread_counts(session: Session, user_id: int, company_id: int) -> dict:
    """Return a dict of {channel_id: unread_count} for a user."""
    memberships = session.query(ChannelMember).filter_by(
        user_id=user_id, company_id=company_id, status="approved"
    ).all()
    counts = {}
    for mem in memberships:
        last_id = mem.last_read_message_id or 0
        unread = session.query(Message).filter(
            Message.channel_id == mem.channel_id,
            Message.id > last_id,
            Message.is_deleted == False,
        ).count()
        if unread > 0:
            counts[mem.channel_id] = unread
    return counts


# ---------------------------------------------------------------------------
# Internal logging helper
# ---------------------------------------------------------------------------

def _log(
    session: Session,
    company_id: Optional[int],
    actor_id: Optional[int],
    user_id: Optional[int],
    action: str,
    target_id: Optional[int] = None,
) -> SecurityLog:
    """Internal helper to append a security log entry (no auto-commit)."""
    entry = SecurityLog(
        company_id=company_id,
        actor_id=actor_id,
        user_id=user_id,
        action=action,
        target_id=target_id,
    )
    session.add(entry)
    return entry


def log_security_action(
    session: Session,
    company_id: Optional[int],
    actor_id: Optional[int],
    user_id: Optional[int],
    action: str,
    target_id: Optional[int] = None,
) -> SecurityLog:
    """Public helper to log a security action and commit."""
    entry = _log(session, company_id, actor_id, user_id, action, target_id)
    session.commit()
    return entry
