from sqlalchemy import JSON, Boolean, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from src.config.database import Base


class Run(Base):
    __tablename__ = 'analysis_runs'

    id: Mapped[int] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(String(140))
    dataset_id: Mapped[int] = mapped_column(ForeignKey('datasets.id'), index=True)
    created_by: Mapped[int] = mapped_column(ForeignKey('accounts.id'))
    created_at: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), index=True)
    settings: Mapped[dict] = mapped_column(JSON)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text)
    # 改号链分组新鲜度：运行时依据的分组指纹与来源修订号。
    grouping_signature: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    chains_signature: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_revision: Mapped[int] = mapped_column(Integer, default=0, server_default='0')
    grouping_stale: Mapped[bool] = mapped_column(Boolean, default=False, server_default='0')
    recompute_count: Mapped[int] = mapped_column(Integer, default=0, server_default='0')
    last_recomputed_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    recomputed_from_id: Mapped[int | None] = mapped_column(
        ForeignKey('analysis_runs.id'), nullable=True, index=True,
    )
