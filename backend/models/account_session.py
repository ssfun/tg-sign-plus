from __future__ import annotations

from sqlalchemy import Column, DateTime, Integer, String, Text

from backend.core.database import Base
from backend.utils.timezone import utcnow_naive


class AccountSession(Base):
    __tablename__ = "account_sessions"

    id = Column(Integer, primary_key=True)
    account_name = Column(String(100), unique=True, nullable=False)
    session_string = Column(Text, nullable=True)
    remark = Column(String(255), nullable=True)
    proxy = Column(Text, nullable=True)
    chat_cache_ttl_minutes = Column(Integer, nullable=False, default=1440)
    created_at = Column(DateTime, default=utcnow_naive, nullable=False)
    updated_at = Column(
        DateTime, default=utcnow_naive, onupdate=utcnow_naive, nullable=False
    )
