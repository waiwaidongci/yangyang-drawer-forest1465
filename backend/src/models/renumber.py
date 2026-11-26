from sqlalchemy import JSON, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from src.config.database import Base


class RenumberRecord(Base):
    """返工改号记录；允许晚到，补录后参与最新分组。"""

    __tablename__ = 'renumber_records'

    id: Mapped[int] = mapped_column(primary_key=True)
    dataset_id: Mapped[int] = mapped_column(ForeignKey('datasets.id'), index=True)
    old_id: Mapped[str] = mapped_column(String(80))
    new_id: Mapped[str] = mapped_column(String(80))
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(24), default='supplement')
    idempotency_key: Mapped[str | None] = mapped_column(String(140), nullable=True, index=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey('accounts.id'), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict | list | None] = mapped_column(JSON, nullable=True)
    sequence: Mapped[int] = mapped_column(Integer, default=0)
