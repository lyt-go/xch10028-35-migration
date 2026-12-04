"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    action: str
    remark: str | None = None


# ---- 保存环境读数迁移 / 修复验收 ----


class MigrationStartPayload(BaseModel):
    batch_size: int = 10


class AcceptancePayload(BaseModel):
    restoration_id: int
    env_record_id: int
    field: str = "温度读数"


class CorrectionPayload(BaseModel):
    env_record_id: int
    measure_point: str
    period: str
    text: str
    field: str = "温度读数"
