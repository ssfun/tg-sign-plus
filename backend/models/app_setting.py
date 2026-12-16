from __future__ import annotations

from sqlalchemy import Column, DateTime, String, Text

from backend.core.database import Base
from backend.utils.timezone import utcnow_naive


class AppSetting(Base):
    __tablename__ = "app_settings"

    key = Column(String(100), primary_key=True)
    value_json = Column(Text, nullable=True)  # JSON string
    updated_at = Column(
        DateTime, default=utcnow_naive, onupdate=utcnow_naive, nullable=False
    )
