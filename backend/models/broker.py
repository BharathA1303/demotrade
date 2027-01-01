"""
BrokerAccount — per-user broker connection storage (PostgreSQL).

Stores ONLY the minimum data needed to authenticate a market-data
WebSocket session.  No demat details, no order-placement credentials.
"""

import uuid
from datetime import datetime, timezone
from sqlalchemy import (
    Column,
    String,
    Boolean,
    Integer,
    DateTime,
    Text,
    ForeignKey,
    UniqueConstraint,
    Index,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from database.connection import Base


def _utcnow():
    return datetime.now(timezone.utc)


class BrokerAccount(Base):
    __tablename__ = "broker_accounts"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    broker = Column(
        String(32), nullable=False, default="zebu", server_default=text("'zebu'")
    )
    broker_user_id = Column(String(128), nullable=True)
    display_name = Column(String(100), nullable=True)

    # Encrypted tokens — see services/broker_crypto.py
    access_token_enc = Column(Text, nullable=True)
    refresh_token_enc = Column(Text, nullable=True)

    token_expiry = Column(DateTime(timezone=True), nullable=True)
    is_active = Column(
        Boolean, default=True, nullable=False, server_default=text("true")
    )
    extra_data_enc = Column(Text, nullable=True)

    # User-supplied broker app credentials (API key/secret, vendor code),
    # encrypted JSON — independent of the session token above. Saved once,
    # editable later, reused on every reconnect/refresh so the user never
    # has to re-type their app credentials. See services/broker_crypto.py.
    credentials_enc = Column(Text, nullable=True)

    # How the session was obtained. Zebu rows are only usable when this is "oauth";
    # anything older is ignored and the user is asked to reconnect.
    auth_method = Column(String(20), nullable=True)
    # Goes up on every connect and disconnect, so late callbacks and refreshes lose.
    connection_version = Column(
        Integer, default=0, nullable=False, server_default=text("0")
    )
    # Short lease that lets one worker at a time renew the token.
    refresh_lease_id = Column(String(36), nullable=True)
    refresh_lease_until = Column(DateTime(timezone=True), nullable=True)

    connected_at = Column(
        DateTime(timezone=True),
        default=_utcnow,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP"),
    )
    last_used_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(
        DateTime(timezone=True),
        default=_utcnow,
        onupdate=_utcnow,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP"),
    )

    # Relationships
    user = relationship("User", backref="broker_accounts")

    # Constraints
    __table_args__ = (
        UniqueConstraint("user_id", "broker", name="uq_user_broker"),
        Index("ix_broker_active", "broker", "is_active"),
    )

    def __repr__(self) -> str:
        uid = str(self.user_id)[:8] if self.user_id else "?"
        return (
            f"<BrokerAccount user={uid} broker={self.broker} active={self.is_active}>"
        )


class BrokerOAuthTransaction(Base):
    """One attempt to connect a broker: short lived, single use, tied to user and browser."""

    __tablename__ = "broker_oauth_transactions"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    broker = Column(String(32), nullable=False)
    # Only hashes of the state and the browser cookie are stored.
    state_hash = Column(String(64), nullable=False, unique=True)
    browser_hash = Column(String(64), nullable=False, unique=True)
    return_to = Column(String(20), nullable=False)
    connection_version = Column(Integer, nullable=False)
    # pending → received → exchanging → (awaiting_confirmation →) completed
    # or cancelled / failed / superseded
    status = Column(String(24), nullable=False)
    code_enc = Column(Text, nullable=True)
    result_enc = Column(Text, nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        default=_utcnow,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP"),
    )
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
