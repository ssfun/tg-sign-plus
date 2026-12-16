from __future__ import annotations

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String

from backend.core.database import Base
from backend.utils.timezone import utcnow_naive


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    token_hash = Column(String(255), unique=True, nullable=False)
    expires_at = Column(DateTime, nullable=False, index=True)
    revoked_at = Column(DateTime, nullable=True)
    replaced_by_token_hash = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=utcnow_naive, nullable=False)
    last_used_at = Column(DateTime, nullable=True)
