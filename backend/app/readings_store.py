"""保存环境读数存量：版本化迁移、迁移凭据、修复验收与校正补报。

与模块仓库共用同一 SQLite 文件，但独立建表：
- env_store_state      存量版本与迁移进度（current_version / migration_state / cursor）
- env_reading_voucher  保存读数迁移凭据（迁移凭据 / 校正凭据 / 采用凭据）
- repair_acceptance    已签署的修复验收（采用值快照随验收保存，不被后续更正改动）
- env_correction       值班记录补报的校正（按 测点+监测时段 幂等，未决/已采纳）

有效读数优先级：已采纳校正凭据 > 迁移凭据（已迁移） > 旧版字符串解析（仅 v1）。
转换失败（待核）的读数不进入兼容查询，也不能作为验收证据。
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
from typing import Any

from app.readings import parse_reading
from app.store import store

READING_FIELDS = ["温度读数", "湿度读数", "光照强度"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS env_store_state (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS env_reading_voucher (
  voucher_id TEXT PRIMARY KEY,
  record_id INTEGER NOT NULL,
  field TEXT NOT NULL,
  kind TEXT NOT NULL,
  original_text TEXT NOT NULL,
  source_unit TEXT,
  source_value REAL,
  std_value REAL,
  std_unit TEXT,
  parse_status TEXT NOT NULL,
  reason TEXT,
  store_version INTEGER NOT NULL,
  superseded_by TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS repair_acceptance (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  restoration_id INTEGER NOT NULL,
  env_record_id INTEGER NOT NULL,
  field TEXT NOT NULL,
  voucher_id TEXT NOT NULL,
  original_text TEXT NOT NULL,
  source_unit TEXT,
  adopted_value REAL NOT NULL,
  adopted_unit TEXT NOT NULL,
  store_version INTEGER NOT NULL,
  status TEXT NOT NULL,
  signed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS env_correction (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  env_record_id INTEGER NOT NULL,
  measure_point TEXT NOT NULL,
  period TEXT NOT NULL,
  field TEXT NOT NULL,
  corrected_text TEXT NOT NULL,
  source_unit TEXT,
  std_value REAL,
  std_unit TEXT,
  status TEXT NOT NULL,
  voucher_id TEXT,
  store_version INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  adopted_at TEXT,
  UNIQUE (env_record_id, measure_point, period)
);
"""

_STATE_DEFAULTS = {
    "current_version": "1",
    "migration_state": "idle",  # idle / migrating / paused / active / rolled_back
    "migration_cursor": "0",
    "target_version": "2",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _row_dict(row: tuple, description) -> dict[str, Any]:
    return {col[0]: row[idx] for idx, col in enumerate(description)}


class ReadingsStore:
    """读数存量的版本与凭据管理。所有写操作在单事务内完成。"""

    MODULE = "conservation_env"

    def __init__(self) -> None:
        with closing(store.connect()) as db, db:
            db.executescript(SCHEMA)
            for key, value in _STATE_DEFAULTS.items():
                db.execute(
                    "INSERT OR IGNORE INTO env_store_state VALUES (?,?)", (key, value)
                )

    # ---- 内部工具 ----

    @staticmethod
    def _state(db) -> dict[str, str]:
        rows = db.execute("SELECT key, value FROM env_store_state").fetchall()
        return {**_STATE_DEFAULTS, **dict(rows)}

    @staticmethod
    def _set_state(db, **kv) -> None:
        for key, value in kv.items():
            db.execute(
                "UPDATE env_store_state SET value=? WHERE key=?", (str(value), key)
            )

    @staticmethod
    def _vouchers(db, where: str = "", params: tuple = ()) -> list[dict[str, Any]]:
        cur = db.execute(
            "SELECT * FROM env_reading_voucher" + (" WHERE " + where if where else "")
            + " ORDER BY record_id, field, store_version, voucher_id",
            params,
        )
        return [_row_dict(r, cur.description) for r in cur.fetchall()]

    def _effective_voucher(self, db, record_id: int, field: str) -> dict[str, Any] | None:
        """当前生效凭据：未被取代且转换成功。校正凭据优先于迁移/采用凭据。"""
        rows = self._vouchers(
            db,
            "record_id=? AND field=? AND superseded_by IS NULL AND parse_status='已迁移'",
            (record_id, field),
        )
        for kind in ("校正凭据", "迁移凭据", "采用凭据"):
            for row in rows:
                if row["kind"] == kind:
                    return row
        return None

    def _effective_reading(self, db, record_id: int, field: str) -> dict[str, Any] | None:
        """当前版本下的有效读数。v2 起不再回退到字符串解析，待核读数不可用。"""
        state = self._state(db)
        version = int(state["current_version"])
        voucher = self._effective_voucher(db, record_id, field)
        if voucher is not None:
            return {
                "voucher_id": voucher["voucher_id"],
                "original_text": voucher["original_text"],
                "source_unit": voucher["source_unit"],
                "std_value": voucher["std_value"],
                "std_unit": voucher["std_unit"],
            }
        if version >= 2:
            return None
        rows = store.read(db, self.MODULE)
        row = next((r for r in rows if r["id"] == record_id), None)
        if row is None:
            return None
        parsed = parse_reading(field, row.get(field))
        if not parsed["ok"]:
            return None
        return {
            "voucher_id": None,
            "original_text": parsed["original_text"],
            "source_unit": parsed["source_unit"],
            "std_value": parsed["std_value"],
            "std_unit": parsed["std_unit"],
        }

    def _snapshot(self, db) -> dict[str, Any]:
        state = self._state(db)
        pending = self._pending_review(db, state)
        return {
            "current_version": int(state["current_version"]),
            "migration_state": state["migration_state"],
            "migration_cursor": int(state["migration_cursor"]),
            "target_version": int(state["target_version"]),
            "total_records": len(store.read(db, self.MODULE)),
            "pending_review": len(pending),
            "corrections": len(self._corrections(db)),
            "monitoring_periods": len(self._periods(db)),
        }

    # ---- 版本与迁移 ----

    def migration_state(self) -> dict[str, Any]:
        with closing(store.connect()) as db:
            return {"ok": True, **self._snapshot(db)}

    def _migrate_row(self, db, row: dict[str, Any], target: int) -> None:
        for field in READING_FIELDS:
            parsed = parse_reading(field, row.get(field))
            voucher_id = f"MIG-v{target}-{row['id']}-{field}"
            effective = self._effective_voucher(db, row["id"], field)
            if effective and effective["kind"] == "校正凭据":
                # 已采纳校正是更新的真实值，新迁移凭据让位于它
                superseded_by = effective["voucher_id"]
            else:
                superseded_by = None
                if effective:
                    # 旧版采用凭据等被本次迁移凭据取代，保持有效凭据唯一
                    db.execute(
                        "UPDATE env_reading_voucher SET superseded_by=?"
                        " WHERE voucher_id=?",
                        (voucher_id, effective["voucher_id"]),
                    )
            db.execute(
                "INSERT OR REPLACE INTO env_reading_voucher VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    voucher_id,
                    row["id"],
                    field,
                    "迁移凭据",
                    parsed["original_text"],
                    parsed.get("source_unit"),
                    parsed.get("source_value"),
                    parsed.get("std_value"),
                    parsed.get("std_unit"),
                    "已迁移" if parsed["ok"] else "待核",
                    "" if parsed["ok"] else parsed["reason"],
                    target,
                    superseded_by,
                    _now(),
                ),
            )

    def start_migration(self, batch_size: int = 10) -> dict[str, Any]:
        """启动/继续存量换版。分批处理，每批一个事务，可暂停后续跑。"""
        if batch_size < 1:
            return {"ok": False, "message": "batch_size 必须为正整数"}
        with closing(store.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            state = self._state(db)
            if state["migration_state"] == "active":
                return {
                    "ok": False,
                    "message": f"读数存量已是 v{state['current_version']}，无需换版",
                    **self._snapshot(db),
                }
            rows = sorted(store.read(db, self.MODULE), key=lambda r: r["id"])
            cursor = int(state["migration_cursor"])
            if state["migration_state"] in ("idle", "rolled_back"):
                # 新一轮换版：目标版本 = 当前版本 + 1，从头扫描（凭据按 id 幂等覆盖）
                target = int(state["current_version"]) + 1
                cursor = 0
            else:
                target = int(state["target_version"])
            batch = rows[cursor:cursor + batch_size]
            for row in batch:
                self._migrate_row(db, row, target)
            cursor += len(batch)
            done = cursor >= len(rows)
            self._set_state(
                db,
                migration_state="active" if done else "migrating",
                migration_cursor=str(cursor),
                target_version=str(target),
                **({"current_version": str(target)} if done else {}),
            )
            message = (
                f"读数存量已切换到 v{target}"
                if done
                else f"换版进行中：已迁移 {cursor}/{len(rows)} 条"
            )
            return {"ok": True, "message": message, **self._snapshot(db)}

    def pause_migration(self) -> dict[str, Any]:
        with closing(store.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            state = self._state(db)
            if state["migration_state"] != "migrating":
                return {
                    "ok": False,
                    "message": f"当前状态为 {state['migration_state']}，无法暂停",
                    **self._snapshot(db),
                }
            self._set_state(db, migration_state="paused")
            return {"ok": True, "message": "换版已暂停", **self._snapshot(db)}

    def rollback(self) -> dict[str, Any]:
        """回切到上一存量版本。凭据与校正保留，复投迁移/校正均幂等。"""
        with closing(store.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            state = self._state(db)
            version = int(state["current_version"])
            if version <= 1:
                return {
                    "ok": False,
                    "message": "读数存量已在初始版本，无法回切",
                    **self._snapshot(db),
                }
            self._set_state(
                db,
                current_version=str(version - 1),
                migration_state="rolled_back",
                migration_cursor="0",
            )
            return {
                "ok": True,
                "message": f"读数存量已回切到 v{version - 1}",
                **self._snapshot(db),
            }

    # ---- 兼容查询与待核 ----

    def compat_readings(self, record_id: int | None = None) -> dict[str, Any]:
        """当前版本的兼容读数视图：只含转换成功的记录，供旧报表与验收使用。"""
        with closing(store.connect()) as db:
            state = self._state(db)
            version = int(state["current_version"])
            items: list[dict[str, Any]] = []
            if version >= 2:
                rows = self._vouchers(
                    db,
                    "superseded_by IS NULL AND parse_status='已迁移'"
                    + (" AND record_id=?" if record_id is not None else ""),
                    (record_id,) if record_id is not None else (),
                )
                # 同一记录同一字段只取一条有效凭据（校正 > 迁移 > 采用）
                priority = {"校正凭据": 0, "迁移凭据": 1, "采用凭据": 2}
                best: dict[tuple, dict[str, Any]] = {}
                for v in rows:
                    key = (v["record_id"], v["field"])
                    if key not in best or priority.get(v["kind"], 9) < priority.get(
                        best[key]["kind"], 9
                    ):
                        best[key] = v
                for v in best.values():
                    items.append(self._compat_item(version, v))
            else:
                records = sorted(store.read(db, self.MODULE), key=lambda r: r["id"])
                for row in records:
                    if record_id is not None and row["id"] != record_id:
                        continue
                    for field in READING_FIELDS:
                        voucher = self._effective_voucher(db, row["id"], field)
                        if voucher is not None:
                            items.append(self._compat_item(version, voucher))
                            continue
                        parsed = parse_reading(field, row.get(field))
                        if parsed["ok"]:
                            items.append({
                                "record_id": row["id"],
                                "field": field,
                                "original_text": parsed["original_text"],
                                "source_unit": parsed["source_unit"],
                                "adopted_value": parsed["std_value"],
                                "adopted_unit": parsed["std_unit"],
                                "voucher_id": None,
                                "store_version": version,
                            })
            return {
                "ok": True,
                "store_version": version,
                "migration_state": state["migration_state"],
                "items": items,
                "total": len(items),
            }

    @staticmethod
    def _compat_item(version: int, v: dict[str, Any]) -> dict[str, Any]:
        return {
            "record_id": v["record_id"],
            "field": v["field"],
            "original_text": v["original_text"],
            "source_unit": v["source_unit"],
            "adopted_value": v["std_value"],
            "adopted_unit": v["std_unit"],
            "voucher_id": v["voucher_id"],
            "store_version": version,
        }

    def _pending_review(self, db, state: dict[str, str]) -> list[dict[str, Any]]:
        """待核列表：迁移中/已换版查凭据表，否则动态解析当前字符串。"""
        migrating = state["migration_state"] in ("migrating", "paused")
        version = int(state["current_version"])
        if migrating or version >= 2:
            target = int(state["target_version"]) if migrating else version
            rows = self._vouchers(
                db, "parse_status='待核' AND store_version=?", (target,)
            )
            return [
                {
                    "record_id": v["record_id"],
                    "field": v["field"],
                    "original_text": v["original_text"],
                    "reason": v["reason"],
                    "store_version": v["store_version"],
                    "voucher_id": v["voucher_id"],
                }
                for v in rows
            ]
        items = []
        for row in sorted(store.read(db, self.MODULE), key=lambda r: r["id"]):
            for field in READING_FIELDS:
                parsed = parse_reading(field, row.get(field))
                if not parsed["ok"]:
                    items.append({
                        "record_id": row["id"],
                        "field": field,
                        "original_text": parsed["original_text"],
                        "reason": parsed["reason"],
                        "store_version": version,
                        "voucher_id": None,
                    })
        return items

    def pending_review(self) -> dict[str, Any]:
        """无单位值/解析失败读数及办理原因；回切前后均可查。"""
        with closing(store.connect()) as db:
            state = self._state(db)
            items = self._pending_review(db, state)
            return {
                "ok": True,
                "store_version": int(state["current_version"]),
                "migration_state": state["migration_state"],
                "items": items,
                "total": len(items),
            }

    # ---- 凭据复核 ----

    def voucher(self, voucher_id: str) -> dict[str, Any] | None:
        with closing(store.connect()) as db:
            rows = self._vouchers(db, "voucher_id=?", (voucher_id,))
            return rows[0] if rows else None

    def vouchers_for(self, record_id: int) -> list[dict[str, Any]]:
        with closing(store.connect()) as db:
            return self._vouchers(db, "record_id=?", (record_id,))

    # ---- 修复验收 ----

    def sign_acceptance(
        self, restoration_id: int, env_record_id: int, field: str = "温度读数"
    ) -> tuple[dict[str, Any] | None, str]:
        """办理修复验收：按当前有效读数签署，采用值快照随验收保存。"""
        if field not in READING_FIELDS:
            return None, f"字段{field}不属于可验收读数"
        if store.find("restoration_record", restoration_id) is None:
            return None, f"修复档案 {restoration_id} 不存在，无法办理验收"
        if store.find(self.MODULE, env_record_id) is None:
            return None, f"环境记录 {env_record_id} 不存在，无法办理验收"
        with closing(store.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            state = self._state(db)
            version = int(state["current_version"])
            reading = self._effective_reading(db, env_record_id, field)
            if reading is None:
                return None, (
                    f"环境记录 {env_record_id} 的{field}转换失败或仍在待核，"
                    "不能作为本轮验收证据"
                )
            voucher_id = reading["voucher_id"]
            if voucher_id is None:
                # 旧版字符串存量：签署同时留存采用凭据，供迁移后复核
                voucher_id = f"LEG-{env_record_id}-{field}"
                db.execute(
                    "INSERT OR IGNORE INTO env_reading_voucher VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        voucher_id, env_record_id, field, "采用凭据",
                        reading["original_text"], reading["source_unit"], None,
                        reading["std_value"], reading["std_unit"],
                        "已迁移", "旧版签署时留存", 1, None, _now(),
                    ),
                )
            cur = db.execute(
                "INSERT INTO repair_acceptance (restoration_id, env_record_id, field,"
                " voucher_id, original_text, source_unit, adopted_value, adopted_unit,"
                " store_version, status, signed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    restoration_id, env_record_id, field, voucher_id,
                    reading["original_text"], reading["source_unit"],
                    reading["std_value"], reading["std_unit"],
                    version, "已签署", _now(),
                ),
            )
            acceptance = self._acceptance(db, cur.lastrowid)
            return acceptance, (
                f"修复验收已签署，采用值 {reading['std_value']}{reading['std_unit']}"
            )

    @staticmethod
    def _acceptance(db, acceptance_id: int) -> dict[str, Any] | None:
        cur = db.execute(
            "SELECT * FROM repair_acceptance WHERE id=?", (acceptance_id,)
        )
        row = cur.fetchone()
        return _row_dict(row, cur.description) if row else None

    def acceptance(self, acceptance_id: int) -> dict[str, Any] | None:
        """已签验收的实际值：返回随验收保存的快照，并附迁移凭据链供复核。"""
        with closing(store.connect()) as db:
            acc = self._acceptance(db, acceptance_id)
            if acc is None:
                return None
            voucher = self._vouchers(db, "voucher_id=?", (acc["voucher_id"],))
            migrations = self._vouchers(
                db,
                "record_id=? AND field=? AND kind='迁移凭据'",
                (acc["env_record_id"], acc["field"]),
            )
            return {
                "acceptance": acc,
                "voucher": voucher[0] if voucher else None,
                "migration_vouchers": migrations,
            }

    def acceptances(self, restoration_id: int | None = None) -> list[dict[str, Any]]:
        with closing(store.connect()) as db:
            where = " WHERE restoration_id=?" if restoration_id is not None else ""
            params = (restoration_id,) if restoration_id is not None else ()
            cur = db.execute(
                "SELECT * FROM repair_acceptance" + where + " ORDER BY id", params
            )
            return [_row_dict(r, cur.description) for r in cur.fetchall()]

    # ---- 值班记录校正 ----

    @staticmethod
    def _corrections(db) -> list[dict[str, Any]]:
        cur = db.execute("SELECT * FROM env_correction ORDER BY id")
        return [_row_dict(r, cur.description) for r in cur.fetchall()]

    @staticmethod
    def _periods(db) -> list[tuple]:
        return db.execute(
            "SELECT DISTINCT env_record_id, measure_point, period FROM env_correction"
        ).fetchall()

    def corrections(self) -> dict[str, Any]:
        with closing(store.connect()) as db:
            items = self._corrections(db)
            return {
                "ok": True,
                "items": items,
                "total": len(items),
                "monitoring_periods": len(self._periods(db)),
            }

    def submit_correction(
        self,
        env_record_id: int,
        measure_point: str,
        period: str,
        text: str,
        field: str = "温度读数",
    ) -> tuple[dict[str, Any] | None, str, bool]:
        """值班记录补报校正。按 测点+监测时段 幂等：复投原校正不重复增加时段。

        返回 (correction, message, duplicated)。
        """
        if field not in READING_FIELDS:
            return None, f"字段{field}不属于可校正读数", False
        if store.find(self.MODULE, env_record_id) is None:
            return None, f"环境记录 {env_record_id} 不存在，无法补报校正", False
        if not measure_point.strip() or not period.strip():
            return None, "测点与监测时段不能为空", False
        parsed = parse_reading(field, text)
        if not parsed["ok"]:
            return None, f"校正读数无法解析：{parsed['reason']}", False
        with closing(store.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            state = self._state(db)
            cur = db.execute(
                "SELECT * FROM env_correction WHERE env_record_id=? AND measure_point=?"
                " AND period=?",
                (env_record_id, measure_point, period),
            )
            row = cur.fetchone()
            if row is not None:
                existing = _row_dict(row, cur.description)
                if existing["corrected_text"] == parsed["original_text"]:
                    return existing, (
                        "同一测点同一监测时段的校正已登记，复投未重复增加监测时段"
                    ), True
                return None, (
                    f"测点{measure_point}在监测时段{period}已存在不同校正"
                    f"（{existing['corrected_text']}），无法复投"
                ), False
            db.execute(
                "INSERT INTO env_correction (env_record_id, measure_point, period, field,"
                " corrected_text, source_unit, std_value, std_unit, status, voucher_id,"
                " store_version, created_at, adopted_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    env_record_id, measure_point, period, field,
                    parsed["original_text"], parsed["source_unit"],
                    parsed["std_value"], parsed["std_unit"],
                    "未决", None, int(state["current_version"]), _now(), None,
                ),
            )
            correction = self._corrections(db)[-1]
            return correction, (
                f"校正已登记为未决：{parsed['original_text']}"
                f" → {parsed['std_value']}{parsed['std_unit']}，采纳前验收仍用原读数"
            ), False

    def adopt_correction(self, correction_id: int) -> tuple[dict[str, Any] | None, str]:
        """采纳校正：签发校正凭据并取代原有效凭据，之后的验收用新值。"""
        with closing(store.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            cur = db.execute(
                "SELECT * FROM env_correction WHERE id=?", (correction_id,)
            )
            row = cur.fetchone()
            if row is None:
                return None, f"校正 {correction_id} 不存在"
            correction = _row_dict(row, cur.description)
            if correction["status"] != "未决":
                return None, f"校正 {correction_id} 已{correction['status']}，不能重复采纳"
            state = self._state(db)
            voucher_id = f"COR-{correction_id}"
            db.execute(
                "UPDATE env_reading_voucher SET superseded_by=?"
                " WHERE record_id=? AND field=? AND superseded_by IS NULL",
                (voucher_id, correction["env_record_id"], correction["field"]),
            )
            db.execute(
                "INSERT OR REPLACE INTO env_reading_voucher VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    voucher_id, correction["env_record_id"], correction["field"],
                    "校正凭据", correction["corrected_text"], correction["source_unit"],
                    None, correction["std_value"], correction["std_unit"],
                    "已迁移", "值班记录校正补报", int(state["current_version"]),
                    None, _now(),
                ),
            )
            db.execute(
                "UPDATE env_correction SET status='已采纳', voucher_id=?, adopted_at=?"
                " WHERE id=?",
                (voucher_id, _now(), correction_id),
            )
            cur = db.execute(
                "SELECT * FROM env_correction WHERE id=?", (correction_id,)
            )
            updated = _row_dict(cur.fetchone(), cur.description)
            return updated, (
                f"校正已采纳：{correction['corrected_text']}"
                f" → {correction['std_value']}{correction['std_unit']}，"
                "已签署的验收不受影响"
            )


readings_store = ReadingsStore()
