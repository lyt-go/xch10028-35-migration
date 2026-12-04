"""保存环境读数迁移与修复验收接口。

读数存量由含单位字符串迁移为「可读的源单位 + 标准读数」结构：
- 换版分批进行，可暂停、可回切，凭据与校正跨版本保留；
- 修复验收按保存读数迁移凭据关联原始单位与采用值，签署后快照不被更正改动；
- 值班记录补报的校正按 测点+监测时段 幂等，未决校正不影响验收；
- 转换失败的读数留在待核，不进入兼容查询，也不能作为验收证据。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.schemas import AcceptancePayload, CorrectionPayload, MigrationStartPayload
from app.services import service_for

router = APIRouter(prefix="/api/conservation-env", tags=["保存环境读数迁移"])


def _service():
    service = service_for("conservation_env")
    if service is None:  # pragma: no cover - 服务已注册
        raise HTTPException(status_code=500, detail="环境服务未注册")
    return service


# ---- 存量换版 ----


@router.get("/migration/state")
def migration_state() -> dict[str, Any]:
    """当前存量版本、迁移进度与待核/校正统计。"""
    return _service().migration_state()


@router.post("/migration/start")
def start_migration(payload: MigrationStartPayload) -> dict[str, Any]:
    """启动或继续存量换版（分批执行）。"""
    return _service().start_migration(payload.batch_size)


@router.post("/migration/pause")
def pause_migration() -> dict[str, Any]:
    """暂停进行中的换版。"""
    return _service().pause_migration()


@router.post("/migration/rollback")
def rollback_migration() -> dict[str, Any]:
    """回切到上一存量版本；凭据与校正保留，复投幂等。"""
    return _service().rollback_migration()


# ---- 兼容查询 / 待核 / 凭据复核 ----


@router.get("/compat-readings")
def compat_readings(record_id: int | None = Query(default=None)) -> dict[str, Any]:
    """当前版本的兼容读数视图（仅转换成功的记录），供旧报表与验收使用。"""
    return _service().compat_readings(record_id)


@router.get("/pending-review")
def pending_review() -> dict[str, Any]:
    """无单位值/解析失败的待核读数及办理原因；回切前后均可查。"""
    return _service().pending_review()


@router.get("/vouchers/{voucher_id}")
def voucher(voucher_id: str) -> dict[str, Any]:
    """按凭据 id 复核：原文本、原单位、采用值与记录 id。"""
    result = _service().voucher(voucher_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"迁移凭据 {voucher_id} 不存在")
    return {"ok": True, "voucher": result}


@router.get("/vouchers")
def vouchers_for(record_id: int = Query(...)) -> dict[str, Any]:
    """某条环境记录的全部保存读数迁移凭据。"""
    items = _service().vouchers_for(record_id)
    return {"ok": True, "items": items, "total": len(items)}


# ---- 修复验收 ----


@router.post("/acceptances")
def sign_acceptance(payload: AcceptancePayload) -> dict[str, Any]:
    """办理修复验收：按当前有效读数签署，采用值快照随验收保存。"""
    acceptance, message = _service().sign_acceptance(
        payload.restoration_id, payload.env_record_id, payload.field
    )
    return {"ok": acceptance is not None, "message": message, "acceptance": acceptance}


@router.get("/acceptances")
def acceptances(restoration_id: int | None = Query(default=None)) -> dict[str, Any]:
    items = _service().acceptances(restoration_id)
    return {"ok": True, "items": items, "total": len(items)}


@router.get("/acceptances/{acceptance_id}")
def acceptance(acceptance_id: int) -> dict[str, Any]:
    """已签验收的实际值与迁移凭据链；已签结果不随后续更正改动。"""
    result = _service().acceptance(acceptance_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"修复验收 {acceptance_id} 不存在")
    return {"ok": True, **result}


# ---- 值班记录校正 ----


@router.post("/corrections")
def submit_correction(payload: CorrectionPayload) -> dict[str, Any]:
    """值班记录补报校正；按 测点+监测时段 幂等，复投不重复增加时段。"""
    correction, message, duplicated = _service().submit_correction(
        payload.env_record_id,
        payload.measure_point,
        payload.period,
        payload.text,
        payload.field,
    )
    return {
        "ok": correction is not None,
        "message": message,
        "correction": correction,
        "duplicated": duplicated,
    }


@router.get("/corrections")
def corrections() -> dict[str, Any]:
    return _service().corrections()


@router.post("/corrections/{correction_id}/adopt")
def adopt_correction(correction_id: int) -> dict[str, Any]:
    """采纳校正：之后的验收用新值，已签署的验收不受影响。"""
    correction, message = _service().adopt_correction(correction_id)
    return {"ok": correction is not None, "message": message, "correction": correction}
