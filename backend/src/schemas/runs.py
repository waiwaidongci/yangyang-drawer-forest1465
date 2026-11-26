from pydantic import BaseModel, ConfigDict, Field

from src.constants.workflow import RunStatus


class RunCreate(BaseModel):
    # 保留 extra='forbid' 的既有契约；改号记录的常见键已显式声明，会被服务层识别。
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    label: str = Field(min_length=2, max_length=140)
    dataset_id: int = Field(gt=0)
    settings: dict[str, float] = Field(default_factory=dict, max_length=20)
    renumbers: list[dict] | None = None
    renumber_records: list[dict] | None = None
    renumber_links: list[dict] | None = None
    links: list[dict] | None = None
    changes: list[dict] | None = None


class RunInfo(BaseModel):
    id: int
    label: str
    dataset_id: int
    created_at: str
    status: RunStatus
    settings: dict
    decision: str | None
    grouping_signature: str | None = None
    grouping_stale: bool = False
    stale: bool = False
    is_effective: bool | None = None
    recompute_count: int = 0
    recomputed_from_id: int | None = None
    last_recomputed_at: str | None = None
    source_revision: int = 0
