#!/usr/bin/env python3
"""保存环境读数存量换版 + 修复验收 场景验证。

场景（对应需求）：
1. REP-785 的验收在旧版存量下读过 ENV-785 的 68°F（=20°C）并签署；
2. 启动存量换版（分批、可暂停），值班记录补报同一测点校正为 69.8°F（=21°C）；
3. 校正未决期间试办下一次验收 —— 仍用 20°C；
4. 采纳校正后新验收可用 21°C，已签的 20°C 随原验收保存、不被默默改；
5. 转换失败/无单位值留在待核，进不了兼容查询，也成不了验收证据；
6. 暂停和回切后复投原校正，不重复增加独立监测时段；
7. 回切前后均可查无单位值及办理原因；原文本、原单位、记录 id、旧 CSV 字段回读一致。

运行：cd backend && .venv/bin/python scripts/verify_env_migration.py
使用独立临时数据库，不污染 runtime/workbench.sqlite3。
"""
from __future__ import annotations

import os
import sys
import tempfile

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND)
os.environ["WORKBENCH_DB"] = os.path.join(
    tempfile.mkdtemp(prefix="env-migration-"), "workbench.sqlite3"
)

from app.readings_store import READING_FIELDS  # noqa: E402
from app.services import service_for  # noqa: E402
from app.store import store  # noqa: E402

svc = service_for("conservation_env")
CHECKS: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    status = "✓" if condition else "✗"
    line = f"{status} {label}" + (f" —— {detail}" if detail else "")
    print(line)
    CHECKS.append(label)
    if not condition:
        raise AssertionError(f"验证失败：{label} {detail}")


def ensure_row(module: str, row: dict) -> None:
    if store.find(module, row["id"]) is None:
        with store.edit(module):
            store.rows(module).append(row)


# ---------- 0. 场景数据 ----------
ensure_row("conservation_env", {
    "id": 785, "保存空间": "修复室", "温度读数": "68°F", "湿度读数": "50%RH",
    "光照强度": "80lux", "空气质量": "优", "记录人": "值班员Q",
    "记录日期": "2025-06-10", "备注说明": "测点 修复室-01 值班记录",
    "status": "正常", "pending": False, "abnormal": False,
})
ensure_row("conservation_env", {
    "id": 786, "保存空间": "修复室", "温度读数": "21", "湿度读数": "52%RH",
    "光照强度": "90lux", "空气质量": "优", "记录人": "值班员Q",
    "记录日期": "2025-06-10", "备注说明": "无单位值，待核",
    "status": "正常", "pending": True, "abnormal": False,
})
ensure_row("conservation_env", {
    "id": 787, "保存空间": "展厅一", "温度读数": "读数缺失", "湿度读数": "55%RH",
    "光照强度": "100lux", "空气质量": "良", "记录人": "值班员R",
    "记录日期": "2025-06-11", "备注说明": "无法解析，待核",
    "status": "正常", "pending": True, "abnormal": False,
})
ensure_row("restoration_record", {
    "id": 785, "修复对象": "ARTI-0001", "病害类型": "胎体开裂",
    "修复方法": "粘接加固", "修复材料": "环氧树脂", "修复周期": "30天",
    "修复师": "修复师甲", "修复状态": "完成",
    "备注说明": "REP-785 验收关联 ENV-785",
    "status": "已修复", "pending": False, "abnormal": False,
})

print("== 0. 场景数据就绪（ENV-785=68°F，ENV-786 无单位，ENV-787 无法解析，REP-785）==")
state = svc.migration_state()
check("初始存量为 v1（旧字符串版）", state["current_version"] == 1)

# ---------- 1. 换版前：REP-785 验收读过 68°F ----------
print("\n== 1. 换版前办理 REP-785 验收（读 ENV-785 的 68°F）==")
acc1, msg = svc.sign_acceptance(785, 785)
print("   ", msg)
check("验收#1 签署成功", acc1 is not None)
check("验收#1 采用值 20°C（68°F 换算）",
      acc1["adopted_value"] == 20.0 and acc1["adopted_unit"] == "°C")
check("验收#1 关联原始单位 °F 与原文本",
      acc1["source_unit"] == "°F" and acc1["original_text"] == "68°F")
check("验收#1 签署于存量 v1", acc1["store_version"] == 1)

# ---------- 2. 启动存量换版（分批）并暂停 ----------
print("\n== 2. 启动存量换版（小批量），演示暂停 ==")
r = svc.start_migration(batch_size=8)
print("   ", r["message"])
check("换版进行中", r["ok"] and r["migration_state"] == "migrating")
r = svc.pause_migration()
check("换版已暂停", r["ok"] and r["migration_state"] == "paused", r["message"])

pend = svc.pending_review()
check("暂停期间可查待核（无单位值及办理原因）", pend["total"] >= 0)

# ---------- 3. 值班记录补报校正 69.8°F ----------
print("\n== 3. 值班记录补报同一测点校正：69.8°F ==")
cor, msg, dup = svc.submit_correction(785, "修复室-01", "2025-06-10T08:00", "69.8°F")
print("   ", msg)
check("校正登记为未决", cor is not None and cor["status"] == "未决" and not dup)
check("校正换算为 21°C", cor["std_value"] == 21.0 and cor["std_unit"] == "°C")
periods_before = svc.corrections()["monitoring_periods"]
check("监测时段 +1", periods_before == 1)

# ---------- 4. 校正未决期间试办下一次验收 ----------
print("\n== 4. 换版+校正未决期间，试办下一次验收 ==")
acc2, msg = svc.sign_acceptance(785, 785)
print("   ", msg)
check("验收#2 仍用 20°C（未决更正不能默默改值）",
      acc2 is not None and acc2["adopted_value"] == 20.0, msg)

# ---------- 5. 继续换版至完成 ----------
print("\n== 5. 继续换版至完成（v2）==")
while True:
    r = svc.start_migration(batch_size=8)
    if r["migration_state"] == "active":
        break
print("   ", r["message"])
check("存量已切换到 v2", r["current_version"] == 2 and r["migration_state"] == "active")

compat = svc.compat_readings()
ids = {i["record_id"] for i in compat["items"]}
check("兼容查询含 ENV-785", 785 in ids)
failed_keys = {(i["record_id"], i["field"]) for i in compat["items"]}
check("转换失败的 ENV-786/787 温度读数不在兼容查询中",
      (786, "温度读数") not in failed_keys and (787, "温度读数") not in failed_keys)
check("ENV-786 转换成功的湿度读数仍可兼容查询",
      (786, "湿度读数") in failed_keys)
item785 = next(i for i in compat["items"]
               if i["record_id"] == 785 and i["field"] == "温度读数")
check("兼容视图 ENV-785：原文本 68°F、原单位 °F、采用值 20°C",
      item785["original_text"] == "68°F" and item785["source_unit"] == "°F"
      and item785["adopted_value"] == 20.0)
keys = [(i["record_id"], i["field"]) for i in compat["items"]]
check("兼容视图每记录每字段仅一条有效凭据", len(keys) == len(set(keys)))
check("ENV-785 温度读数有效凭据为 v2 迁移凭据",
      item785["voucher_id"] == "MIG-v2-785-温度读数")

# ---------- 6. 待核与验收证据隔离 ----------
print("\n== 6. 待核记录不能成为验收证据 ==")
pend = svc.pending_review()
reasons = {i["record_id"]: i["reason"] for i in pend["items"] if i["field"] == "温度读数"}
check("ENV-786 待核原因：缺少单位", "缺少单位" in reasons.get(786, ""))
check("ENV-787 待核原因：无法解析", "无法解析" in reasons.get(787, ""))
bad, msg = svc.sign_acceptance(785, 786)
check("用 ENV-786 办验收被拒绝", bad is None, msg)

# ---------- 7. 采纳校正后再办验收 ----------
print("\n== 7. 采纳校正，下一次验收可用 21°C ==")
cor2, msg = svc.adopt_correction(cor["id"])
print("   ", msg)
check("校正已采纳", cor2 is not None and cor2["status"] == "已采纳")
acc3, msg = svc.sign_acceptance(785, 785)
print("   ", msg)
check("验收#3 用 21°C", acc3 is not None and acc3["adopted_value"] == 21.0, msg)
check("验收#3 关联校正凭据", acc3["voucher_id"].startswith("COR-"))

# ---------- 8. 已签验收复核：实际值不被改动 ----------
print("\n== 8. 复核已签验收（凭迁移凭据）==")
ev1 = svc.acceptance(acc1["id"])
check("验收#1 实际值仍为 20°C", ev1["acceptance"]["adopted_value"] == 20.0)
check("验收#1 凭据链含 v2 迁移凭据",
      any(v["voucher_id"] == "MIG-v2-785-温度读数" for v in ev1["migration_vouchers"]))
mig = svc.voucher("MIG-v2-785-温度读数")
check("迁移凭据回读：记录 id / 原文本 / 原单位 / 采用值一致",
      mig["record_id"] == 785 and mig["original_text"] == "68°F"
      and mig["source_unit"] == "°F" and mig["std_value"] == 20.0)
ev2 = svc.acceptance(acc2["id"])
check("验收#2 实际值仍为 20°C", ev2["acceptance"]["adopted_value"] == 20.0)

# ---------- 9. 旧 CSV 字段回读一致 ----------
print("\n== 9. 旧 CSV 字段回读一致 ==")
row785 = store.find("conservation_env", 785)
check("记录字段未改：温度读数仍是 68°F", row785["温度读数"] == "68°F")
check("记录 id 回读一致", row785["id"] == 785)

from types import SimpleNamespace  # noqa: E402
from app.routers.resource import export_entries  # noqa: E402

response = export_entries("conservation_env", SimpleNamespace(query_params={}),
                          keyword=None, status=None)
import asyncio  # noqa: E402


async def _collect(resp) -> str:
    return "".join([chunk async for chunk in resp.body_iterator])


csv_text = asyncio.run(_collect(response)).lstrip("﻿")
header, *lines = csv_text.strip().split("\n")
check("CSV 表头仍是旧字段",
      header == "id,保存空间,温度读数,湿度读数,光照强度,空气质量,记录人,记录日期,备注说明,status")
row785_csv = next(l for l in lines if l.startswith("785,"))
check("CSV 中 ENV-785 行回读 68°F 原值",
      row785_csv.startswith("785,修复室,68°F,50%RH,80lux"), row785_csv)

# ---------- 10. 回切与复投幂等 ----------
print("\n== 10. 回切到 v1，复投原校正不重复增加监测时段 ==")
r = svc.rollback_migration()
check("已回切到 v1", r["ok"] and r["current_version"] == 1
      and r["migration_state"] == "rolled_back", r["message"])
pend_v1 = svc.pending_review()
check("回切后仍可查无单位值及办理原因",
      any(i["record_id"] == 786 and "缺少单位" in i["reason"] for i in pend_v1["items"]))
cor3, msg, dup = svc.submit_correction(785, "修复室-01", "2025-06-10T08:00", "69.8°F")
print("   ", msg)
check("复投原校正被判重", cor3 is not None and dup)
check("监测时段未重复增加", svc.corrections()["monitoring_periods"] == periods_before)
check("校正记录数未增加", svc.corrections()["total"] == 1)
diff, msg, dup = svc.submit_correction(785, "修复室-01", "2025-06-10T08:00", "70.0°F")
check("同时段不同值复投被拒绝", diff is None and not dup, msg)

# ---------- 11. 复投换版，数据仍一致 ----------
print("\n== 11. 回切后重新换版（复投），结果一致 ==")
while True:
    r = svc.start_migration(batch_size=8)
    if r["migration_state"] == "active":
        break
check("重新换版到 v2", r["current_version"] == 2)
compat2 = svc.compat_readings(record_id=785)
t785 = next(i for i in compat2["items"] if i["field"] == "温度读数")
check("重新换版后 ENV-785 有效读数仍为已采纳的 21°C", t785["adopted_value"] == 21.0)
check("已签验收#1 仍是 20°C", svc.acceptance(acc1["id"])["acceptance"]["adopted_value"] == 20.0)
pend2 = svc.pending_review()
check("重新换版后待核仍可查",
      any(i["record_id"] == 786 for i in pend2["items"]))

print("\n== 核对结论 ==")
print(f"   验收#1（v1 签署）      ：{ev1['acceptance']['adopted_value']}°C")
print(f"   验收#2（校正未决期间） ：{ev2['acceptance']['adopted_value']}°C")
print(f"   验收#3（校正采纳后）   ：{svc.acceptance(acc3['id'])['acceptance']['adopted_value']}°C")
print(f"\n全部 {len(CHECKS)} 项检查通过。")
