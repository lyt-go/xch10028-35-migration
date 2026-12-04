"""保存环境 -- 文物保存环境监测。关联修复后的文物，检测温湿度和光照。

读数存量已版本化：含单位字符串迁移为「可读的源单位 + 标准读数」结构，
迁移凭据、修复验收与值班校正由 app.readings_store 持久化，本服务做领域分派。
"""
from __future__ import annotations
from typing import Any
from app.readings_store import readings_store
from app.services.base import BaseModuleService
from app.store import store


class ConservationEnvService(BaseModuleService):
    MODULE = "conservation_env"
    ENTITY = "环境记录"
    LIST_FIELDS = ["保存空间", "温度读数", "湿度读数", "光照强度", "空气质量", "记录人", "记录日期", "备注说明"]
    REQUIRED_FIELDS = ["保存空间", "温度读数", "湿度读数"]
    STATUS_ORDER = ["正常", "已超标", "已调整", "持续异常"]
    ACTION_RULES = {"记录数据": "正常", "标记超标": "已超标", "调整环境": "已调整"}
    NEGATIVE_ACTIONS = []
    LINK_FIELD = "保存空间"
    LINK_TARGET = "restoration_record"
    LINK_TARGET_FIELD = "修复对象"
    CROSS_CHECK = []

    def env_alert_summary(self) -> dict[str, Any]:
        """环境告警摘要：按空间统计异常并关联修复状态。"""
        rows = store.rows(self.MODULE)
        by_space = {}
        for r in rows:
            sp = r.get("保存空间", "未知")
            if sp not in by_space:
                by_space[sp] = {"total": 0, "abnormal": 0, "records": []}
            by_space[sp]["total"] += 1
            if r.get("status") in ("已超标", "持续异常"):
                by_space[sp]["abnormal"] += 1
            by_space[sp]["records"].append({
                "id": r["id"], "date": r.get("记录日期"),
                "temp": r.get("温度读数"), "humidity": r.get("湿度读数"),
                "light": r.get("光照强度"), "status": r.get("status"),
            })
        alerts = [{"space": k, **v} for k, v in by_space.items() if v["abnormal"] > 0]
        return {
            "ok": True, "total_records": len(rows),
            "total_abnormal": sum(1 for r in rows if r.get("status") in ("已超标", "持续异常")),
            "by_space": by_space, "alerts": alerts,
        }

    # ---- 读数存量换版（含单位字符串 → 源单位 + 标准读数） ----

    def migration_state(self) -> dict[str, Any]:
        return readings_store.migration_state()

    def start_migration(self, batch_size: int = 10) -> dict[str, Any]:
        return readings_store.start_migration(batch_size)

    def pause_migration(self) -> dict[str, Any]:
        return readings_store.pause_migration()

    def rollback_migration(self) -> dict[str, Any]:
        return readings_store.rollback()

    # ---- 兼容查询 / 待核 / 凭据复核 ----

    def compat_readings(self, record_id: int | None = None) -> dict[str, Any]:
        return readings_store.compat_readings(record_id)

    def pending_review(self) -> dict[str, Any]:
        return readings_store.pending_review()

    def voucher(self, voucher_id: str) -> dict[str, Any] | None:
        return readings_store.voucher(voucher_id)

    def vouchers_for(self, record_id: int) -> list[dict[str, Any]]:
        return readings_store.vouchers_for(record_id)

    # ---- 修复验收 ----

    def sign_acceptance(
        self, restoration_id: int, env_record_id: int, field: str = "温度读数"
    ) -> tuple[dict[str, Any] | None, str]:
        return readings_store.sign_acceptance(restoration_id, env_record_id, field)

    def acceptance(self, acceptance_id: int) -> dict[str, Any] | None:
        return readings_store.acceptance(acceptance_id)

    def acceptances(self, restoration_id: int | None = None) -> list[dict[str, Any]]:
        return readings_store.acceptances(restoration_id)

    # ---- 值班记录校正 ----

    def submit_correction(
        self,
        env_record_id: int,
        measure_point: str,
        period: str,
        text: str,
        field: str = "温度读数",
    ) -> tuple[dict[str, Any] | None, str, bool]:
        return readings_store.submit_correction(
            env_record_id, measure_point, period, text, field
        )

    def adopt_correction(self, correction_id: int) -> tuple[dict[str, Any] | None, str]:
        return readings_store.adopt_correction(correction_id)

    def corrections(self) -> dict[str, Any]:
        return readings_store.corrections()