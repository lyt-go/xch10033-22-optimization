"""工段确认凭证领域服务。

把“分段施工量”的办理从进度记录的自由文本升级为带米数区间的凭证流：

  完成申请(待确认) ──确认──▶ 工段确认凭证(明确凭证号，可查回原确认)
                              │            └─ 区间重叠 → 冲突标记，先核验后预审
                              ▼
                        完结预审（按凭证并集复算有效长度，未确认区间不计入）
                              │
              已确认区间可先领取下一段施工单（占用范围防重发，冲突可退回）
                              ▼
                        依据凭证办理方案完结

全部校验与写入在同一个 IMMEDIATE 事务内完成，并发提交被数据库写锁串行化。
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from app.segment_ledger import ledger_store
from app.segment_ledger.intervals import (
    Interval,
    merge_intervals,
    overlap_pairs,
    round_length,
    subtract_intervals,
    union_length,
    validate_interval,
)
from app.store import store

APPLICATION_STATUSES = ("待确认", "已确认", "已驳回")
VOUCHER_NO_PREFIX = "SEG-CFM"
CLAIM_NO_PREFIX = "WORK-ORDER"


def plan_code_of(plan_id: int) -> str:
    return f"REMEDY-{plan_id:03d}"


class SegmentLedgerService:
    """所有方法返回 (payload, error)；error 非空表示业务校验未通过。"""

    # ------------------------------------------------------------------ #
    # 读取侧：任何时刻都能从凭证重新复算，不依赖可变的累计字段
    # ------------------------------------------------------------------ #
    def effective_progress(self, plan_id: int, segment_code: str) -> dict[str, Any]:
        with closing_db() as db:
            return self._effective_progress(db, plan_id, segment_code)

    def _active_vouchers(self, db: sqlite3.Connection, plan_id: int,
                         segment_code: str) -> list[dict[str, Any]]:
        return ledger_store.fetch_all(
            db,
            "SELECT * FROM segment_vouchers WHERE plan_id=? AND segment_code=? "
            "AND revoked=0 ORDER BY start_meter, id",
            (plan_id, segment_code),
        )

    def _effective_progress(self, db: sqlite3.Connection, plan_id: int,
                            segment_code: str) -> dict[str, Any]:
        """同一批准工段的有效进度 = 有效凭证区间并集长度（重叠只算一次）。"""
        vouchers = self._active_vouchers(db, plan_id, segment_code)
        intervals = merge_intervals(
            (v["start_meter"], v["end_meter"]) for v in vouchers
        )
        effective = union_length(intervals)
        pending = ledger_store.fetch_all(
            db,
            "SELECT * FROM segment_applications WHERE plan_id=? AND segment_code=? "
            "AND status='待确认' ORDER BY id",
            (plan_id, segment_code),
        )
        unresolved = [v for v in vouchers if v["conflict_flag"] and not v["conflict_resolved"]]
        return {
            "plan_id": plan_id,
            "plan_code": plan_code_of(plan_id),
            "segment_code": segment_code,
            "effective_intervals": [[a, b] for a, b in intervals],
            "effective_length": effective,
            "confirmed_count": len(vouchers),
            "voucher_nos": [v["voucher_no"] for v in vouchers],
            "pending_count": len(pending),
            "pending_intervals": [
                [a["start_meter"], a["end_meter"]] for a in pending
            ],
            "unresolved_conflict_count": len(unresolved),
            "unresolved_conflict_voucher_nos": [v["voucher_no"] for v in unresolved],
        }

    def claimable(self, plan_id: int, segment_code: str) -> dict[str, Any]:
        with closing_db() as db:
            return self.claimable_ranges(db, plan_id, segment_code)

    def claimable_ranges(self, db: sqlite3.Connection, plan_id: int,
                         segment_code: str) -> dict[str, Any]:
        """可领取区间 = 已确认凭证并集 − 仍处于“已领取”状态的施工单占用。"""
        vouchers = self._active_vouchers(db, plan_id, segment_code)
        confirmed: list[Interval] = [
            (v["start_meter"], v["end_meter"]) for v in vouchers
        ]
        active_claims = ledger_store.fetch_all(
            db,
            "SELECT * FROM construction_claims WHERE plan_id=? AND segment_code=? "
            "AND status='已领取' ORDER BY id",
            (plan_id, segment_code),
        )
        occupied: list[Interval] = [
            (c["start_meter"], c["end_meter"]) for c in active_claims
        ]
        free = subtract_intervals(confirmed, occupied)
        return {
            "plan_id": plan_id,
            "plan_code": plan_code_of(plan_id),
            "segment_code": segment_code,
            "confirmed_intervals": [[a, b] for a, b in merge_intervals(confirmed)],
            "occupied_intervals": [[a, b] for a, b in merge_intervals(occupied)],
            "claimable_intervals": [[a, b] for a, b in free],
            "claimable_length": round_length(sum(b - a for a, b in free)),
            "active_claim_nos": [c["claim_no"] for c in active_claims],
        }

    # ------------------------------------------------------------------ #
    # 申请侧：两个负责人从不同页面提交，幂等键防回包重放重复入账
    # ------------------------------------------------------------------ #
    def submit_application(self, payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        with ledger_store.transaction() as db:
            key = str(payload.get("idempotency_key") or "").strip()
            if not key:
                return None, "缺少幂等键 idempotency_key，施工回执重放将无法识别"
            cached = ledger_store.stored_response(db, key)
            if cached is not None:
                return {**cached, "replayed": True}, None

            error = self._validate_plan_and_interval(payload)
            if error:
                return None, error
            duplicate = ledger_store.fetch_one(
                db,
                "SELECT * FROM segment_applications WHERE idempotency_key=?",
                (key,),
            )
            if duplicate is not None:
                response = {"application": duplicate, "replayed": True}
                ledger_store.save_response(db, key, "submit_application", response)
                return response, None

            plan_id = int(payload["plan_id"])
            start, end = float(payload["start_meter"]), float(payload["end_meter"])
            now = _utc_now()
            cursor = db.execute(
                "INSERT INTO segment_applications "
                "(plan_id, plan_code, segment_code, start_meter, end_meter, length_meter, "
                "leader, source_page, idempotency_key, status, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    plan_id, plan_code_of(plan_id), str(payload["segment_code"]).strip(),
                    start, end, round_length(end - start), str(payload["leader"]).strip(),
                    str(payload.get("source_page") or "").strip(), key,
                    "待确认", now,
                ),
            )
            application = ledger_store.fetch_one(
                db, "SELECT * FROM segment_applications WHERE id=?", (cursor.lastrowid,))
            response = {"application": application, "replayed": False}
            ledger_store.save_response(db, key, "submit_application", response)
            return response, None

    def confirm_application(self, application_id: int,
                            idempotency_key: str) -> tuple[dict[str, Any] | None, str | None]:
        with ledger_store.transaction() as db:
            key = idempotency_key.strip()
            if not key:
                return None, "缺少幂等键 idempotency_key"
            cached = ledger_store.stored_response(db, key)
            if cached is not None:
                return {**cached, "replayed": True}, None

            application = ledger_store.fetch_one(
                db, "SELECT * FROM segment_applications WHERE id=?", (application_id,))
            if application is None:
                return None, f"完成申请 {application_id} 不存在"
            if application["status"] == "已确认":
                # 施工回执丢失后查回原确认：返回原凭证，绝不重复生成。
                voucher = ledger_store.fetch_one(
                    db, "SELECT * FROM segment_vouchers WHERE id=?",
                    (application["voucher_id"],))
                response = {"application": application, "voucher": voucher, "replayed": True}
                ledger_store.save_response(db, key, "confirm_application", response)
                return response, None
            if application["status"] != "待确认":
                return None, f"申请当前状态为「{application['status']}」，无法确认"

            voucher_no = self._next_voucher_no(db)
            now = _utc_now()
            cursor = db.execute(
                "INSERT INTO segment_vouchers "
                "(voucher_no, application_id, plan_id, plan_code, segment_code, "
                "start_meter, end_meter, leader, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    voucher_no, application_id, application["plan_id"],
                    application["plan_code"], application["segment_code"],
                    application["start_meter"], application["end_meter"],
                    application["leader"], now,
                ),
            )
            voucher_id = cursor.lastrowid
            db.execute(
                "UPDATE segment_applications SET status='已确认', voucher_id=?, confirmed_at=? "
                "WHERE id=?",
                (voucher_id, now, application_id),
            )
            # 同一工段内与既有凭证覆盖同一米数位置 → 双方都打冲突标记，等待重叠核验。
            siblings = self._active_vouchers(db, application["plan_id"],
                                             application["segment_code"])
            new_voucher = ledger_store.fetch_one(
                db, "SELECT * FROM segment_vouchers WHERE id=?", (voucher_id,))
            for left_no, right_no in overlap_pairs(siblings):
                db.execute(
                    "UPDATE segment_vouchers SET conflict_flag=1, conflict_resolved=0 "
                    "WHERE voucher_no IN (?,?) AND revoked=0",
                    (left_no, right_no),
                )
            voucher = ledger_store.fetch_one(
                db, "SELECT * FROM segment_vouchers WHERE id=?", (voucher_id,))
            refreshed = ledger_store.fetch_one(
                db, "SELECT * FROM segment_applications WHERE id=?", (application_id,))
            response = {
                "application": refreshed,
                "voucher": voucher,
                "replayed": False,
                "overlap": bool(voucher["conflict_flag"]),
            }
            ledger_store.save_response(db, key, "confirm_application", response)
            return response, None

    def resolve_overlap(self, voucher_nos: list[str],
                        idempotency_key: str,
                        revoke: list[str] | None = None) -> tuple[dict[str, Any] | None, str | None]:
        """重叠核验：确认凭证有效（并集天然去重），或撤销重复申报的凭证。"""
        with ledger_store.transaction() as db:
            key = idempotency_key.strip()
            if not key:
                return None, "缺少幂等键 idempotency_key"
            cached = ledger_store.stored_response(db, key)
            if cached is not None:
                return {**cached, "replayed": True}, None
            targets = [no.strip() for no in voucher_nos if no.strip()]
            if not targets:
                return None, "请提供需要核验的凭证号"
            vouchers = ledger_store.fetch_all(
                db, f"SELECT * FROM segment_vouchers WHERE voucher_no IN "
                    f"({','.join('?' for _ in targets)}) AND revoked=0",
                tuple(targets),
            )
            if len(vouchers) != len(set(targets)):
                return None, "存在已撤销或不存在的凭证号，请先核对凭证台账"
            plan_ids = {v["plan_id"] for v in vouchers}
            segments = {v["segment_code"] for v in vouchers}
            if len(plan_ids) != 1 or len(segments) != 1:
                return None, "重叠核验只能在同一方案、同一工段的凭证之间办理"

            revoked_nos = [no.strip() for no in (revoke or []) if no.strip()]
            for no in revoked_nos:
                if no not in targets:
                    return None, f"撤销凭证 {no} 不在本次核验范围内"
                occupied = ledger_store.fetch_one(
                    db,
                    "SELECT id FROM construction_claims WHERE status='已领取' "
                    "AND source_voucher_nos_json LIKE ?",
                    (f'%"{no}"%',),
                )
                if occupied is not None:
                    return None, f"凭证 {no} 已被有效施工单占用，请先退回施工单再撤销"
            for no in revoked_nos:
                db.execute(
                    "UPDATE segment_vouchers SET revoked=1, conflict_resolved=1, "
                    "revoke_reason=? WHERE voucher_no=?",
                    ("重叠核验撤销重复申报", no),
                )
                db.execute(
                    "UPDATE segment_applications SET status='已驳回' "
                    "WHERE voucher_id=(SELECT id FROM segment_vouchers WHERE voucher_no=?)",
                    (no,),
                )
            db.execute(
                "UPDATE segment_vouchers SET conflict_resolved=1 "
                "WHERE voucher_no IN ({})".format(",".join("?" for _ in targets)),
                tuple(targets),
            )
            progress = self._effective_progress(db, plan_ids.pop(), segments.pop())
            response = {"resolved_voucher_nos": targets, "revoked_voucher_nos": revoked_nos,
                        "effective_progress": progress}
            ledger_store.save_response(db, key, "resolve_overlap", response)
            return response, None

    # ------------------------------------------------------------------ #
    # 预审与完结：方案只读明确凭证，未确认/冲突区间一律挡住
    # ------------------------------------------------------------------ #
    def precheck(self, plan_id: int, segment_code: str) -> dict[str, Any]:
        with ledger_store.transaction() as db:
            plan_error = self._plan_exists_error(plan_id)
            if plan_error:
                return {"ok": False, "error": plan_error}
            progress = self._effective_progress(db, plan_id, segment_code)
            blockers: list[str] = []
            if progress["pending_count"]:
                blockers.append(
                    f"尚有 {progress['pending_count']} 份完成申请未确认，"
                    f"未核实区间 {progress['pending_intervals']} 不能记为已完工"
                )
            if progress["unresolved_conflict_count"]:
                blockers.append(
                    "凭证 "
                    + "、".join(progress["unresolved_conflict_voucher_nos"])
                    + " 存在重叠在途冲突，须先完成重叠核验"
                )
            if progress["effective_length"] <= 0:
                blockers.append("该工段还没有有效确认凭证，无法预审")
            passed = not blockers
            cursor = db.execute(
                "INSERT INTO plan_prechecks "
                "(plan_id, plan_code, segment_code, effective_length, confirmed_length, "
                "pending_count, unresolved_conflict_count, passed, intervals_json, "
                "voucher_nos_json, blockers_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    plan_id, plan_code_of(plan_id), segment_code,
                    progress["effective_length"], progress["effective_length"],
                    progress["pending_count"], progress["unresolved_conflict_count"],
                    int(passed), json.dumps(progress["effective_intervals"]),
                    json.dumps(progress["voucher_nos"], ensure_ascii=False),
                    json.dumps(blockers, ensure_ascii=False), _utc_now(),
                ),
            )
            snapshot = ledger_store.fetch_one(
                db, "SELECT * FROM plan_prechecks WHERE id=?", (cursor.lastrowid,))
            claimable = self.claimable_ranges(db, plan_id, segment_code)
            return {"ok": True, "precheck": snapshot, "passed": passed,
                    "blockers": blockers, "effective_progress": progress,
                    "claimable": claimable}

    def close_plan(self, plan_id: int, segment_codes: list[str],
                   idempotency_key: str) -> tuple[dict[str, Any] | None, str | None]:
        """项目审批依据实际完成段办理完结：先核验每段都有通过的预审凭证。

        台账库先落“完结标记”，再更新方案库状态；任一步骤中途失败，重试都会
        从标记恢复，不会重复累计也不会漏掉方案状态更新。
        """
        key = idempotency_key.strip()
        if not key:
            return None, "缺少幂等键 idempotency_key"
        with ledger_store.transaction() as db:
            key = idempotency_key.strip()
            if not key:
                return None, "缺少幂等键 idempotency_key"
            cached = ledger_store.stored_response(db, key)
            if cached is not None:
                cached = {**cached, "replayed": True}
                # 回包恢复：顺带把可能未落地的方案状态补齐。
                cached["plan"] = self._ensure_plan_status_closed(plan_id)
                return cached, None
            plan_error = self._plan_exists_error(plan_id)
            if plan_error:
                return None, plan_error
            if not segment_codes:
                return None, "请指定需要完结的工段"
            evidence: list[dict[str, Any]] = []
            for segment_code in segment_codes:
                latest = ledger_store.fetch_one(
                    db,
                    "SELECT * FROM plan_prechecks WHERE plan_id=? AND segment_code=? "
                    "ORDER BY id DESC LIMIT 1",
                    (plan_id, segment_code),
                )
                if latest is None or not latest["passed"]:
                    return None, f"工段「{segment_code}」缺少通过的完结预审，不能办理方案完结"
                # 预审通过后凭证被撤销/冲突回退的，最新事实必须仍然成立。
                progress = self._effective_progress(db, plan_id, segment_code)
                if progress["pending_count"] or progress["unresolved_conflict_count"]:
                    return None, f"工段「{segment_code}」预审后出现新的未确认申请或冲突，需重新预审"
                if progress["effective_length"] != latest["effective_length"]:
                    return None, (
                        f"工段「{segment_code}」有效长度已变化"
                        f"（{latest['effective_length']} → {progress['effective_length']}），请重新预审"
                    )
                evidence.append({"precheck": latest, "progress": progress})

            existing = ledger_store.fetch_one(
                db, "SELECT * FROM plan_closure_markers WHERE plan_id=?", (plan_id,))
            if existing is None:
                db.execute(
                    "INSERT INTO plan_closure_markers "
                    "(plan_id, idempotency_key, evidence_json, created_at) VALUES (?,?,?,?)",
                    (plan_id, key, json.dumps(evidence, ensure_ascii=False), _utc_now()),
                )
            response = {"segments": evidence, "recovered": existing is not None}
            ledger_store.save_response(db, key, "close_plan", response)

        response["plan"] = self._ensure_plan_status_closed(plan_id)
        return response, None

    def _ensure_plan_status_closed(self, plan_id: int) -> dict[str, Any]:
        """按台账完结标记把方案置为已完结；已经完结则原样返回，保证可重入。"""
        with store.edit("remedy_plan"):
            entry = store.find("remedy_plan", plan_id)
            if entry is None:
                raise LedgerError(f"修复方案 {plan_id} 不存在或已归档")
            if entry.get("status") != "已完结":
                entry["status"] = "已完结"
                entry["pending"] = False
            return dict(entry)

    # ------------------------------------------------------------------ #
    # 施工单：已确认区间可先开工，领取即占用，在途冲突可退回可领取池
    # ------------------------------------------------------------------ #
    def claim_work_order(self, payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        with ledger_store.transaction() as db:
            key = str(payload.get("idempotency_key") or "").strip()
            if not key:
                return None, "缺少幂等键 idempotency_key"
            cached = ledger_store.stored_response(db, key)
            if cached is not None:
                return {**cached, "replayed": True}, None
            error = self._validate_plan_and_interval(payload)
            if error:
                return None, error
            plan_id = int(payload["plan_id"])
            segment_code = str(payload["segment_code"]).strip()
            team = str(payload.get("team") or "").strip()
            if not team:
                return None, "缺少施工班组 team"
            start, end = float(payload["start_meter"]), float(payload["end_meter"])
            wanted: Interval = (start, end)

            claimable = self.claimable_ranges(db, plan_id, segment_code)
            free_intervals = [tuple(item) for item in claimable["claimable_intervals"]]
            covering = [
                interval for interval in free_intervals
                if interval[0] <= start and end <= interval[1]
            ]
            if not covering:
                return None, (
                    f"申请领取区间 [{start}, {end}) 不在当前可领取范围 "
                    f"{claimable['claimable_intervals']} 内，已领取部分不能重复派给另一个班组"
                )
            backing = self._vouchers_covering(db, plan_id, segment_code, wanted)
            claim_no = self._next_claim_no(db)
            cursor = db.execute(
                "INSERT INTO construction_claims "
                "(claim_no, plan_id, plan_code, segment_code, team, start_meter, end_meter, "
                "source_voucher_nos_json, status, idempotency_key, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    claim_no, plan_id, plan_code_of(plan_id), segment_code, team,
                    start, end, json.dumps(backing, ensure_ascii=False),
                    "已领取", key, _utc_now(),
                ),
            )
            claim = ledger_store.fetch_one(
                db, "SELECT * FROM construction_claims WHERE id=?", (cursor.lastrowid,))
            after = self.claimable_ranges(db, plan_id, segment_code)
            response = {"claim": claim, "claimable_after": after}
            ledger_store.save_response(db, key, "claim_work_order", response)
            return response, None

    def return_work_order(self, claim_id: int, reason: str,
                          idempotency_key: str) -> tuple[dict[str, Any] | None, str | None]:
        """在途冲突未处理清楚时，原确认号随施工单退回，区间重新可领取。"""
        with ledger_store.transaction() as db:
            key = idempotency_key.strip()
            if not key:
                return None, "缺少幂等键 idempotency_key"
            cached = ledger_store.stored_response(db, key)
            if cached is not None:
                return {**cached, "replayed": True}, None
            claim = ledger_store.fetch_one(
                db, "SELECT * FROM construction_claims WHERE id=?", (claim_id,))
            if claim is None:
                return None, f"施工单 {claim_id} 不存在"
            if claim["status"] == "已退回":
                response = {"claim": claim, "replayed": True}
                ledger_store.save_response(db, key, "return_work_order", response)
                return response, None
            db.execute(
                "UPDATE construction_claims SET status='已退回', return_reason=?, returned_at=? "
                "WHERE id=?",
                (reason.strip() or "在途冲突退回", _utc_now(), claim_id),
            )
            refreshed = ledger_store.fetch_one(
                db, "SELECT * FROM construction_claims WHERE id=?", (claim_id,))
            claimable = self.claimable_ranges(db, plan_id=refreshed["plan_id"],
                                              segment_code=refreshed["segment_code"])
            response = {"claim": refreshed, "claimable_after": claimable}
            ledger_store.save_response(db, key, "return_work_order", response)
            return response, None

    # ------------------------------------------------------------------ #
    # 台账查询：已结案历史阶段可查原长度和来源凭证
    # ------------------------------------------------------------------ #
    def list_applications(self, plan_id: int | None = None,
                          segment_code: str | None = None) -> list[dict[str, Any]]:
        sql, params = "SELECT * FROM segment_applications", []
        sql, params = self._apply_scope(sql, params, plan_id, segment_code)
        with closing_db() as db:
            return ledger_store.fetch_all(db, sql + " ORDER BY id", tuple(params))

    def list_vouchers(self, plan_id: int | None = None,
                      segment_code: str | None = None,
                      include_revoked: bool = True) -> list[dict[str, Any]]:
        sql = "SELECT * FROM segment_vouchers"
        params: list[Any] = []
        if not include_revoked:
            sql += " WHERE revoked=0"
        if plan_id is not None:
            sql += " WHERE" if "WHERE" not in sql else " AND"
            sql += " plan_id=?"
            params.append(plan_id)
        if segment_code:
            sql += " WHERE" if "WHERE" not in sql else " AND"
            sql += " segment_code=?"
            params.append(segment_code)
        with closing_db() as db:
            return ledger_store.fetch_all(db, sql + " ORDER BY id", tuple(params))

    def list_prechecks(self, plan_id: int | None = None,
                       segment_code: str | None = None) -> list[dict[str, Any]]:
        sql, params = "SELECT * FROM plan_prechecks", []
        sql, params = self._apply_scope(sql, params, plan_id, segment_code)
        with closing_db() as db:
            return ledger_store.fetch_all(db, sql + " ORDER BY id DESC", tuple(params))

    def list_claims(self, plan_id: int | None = None,
                    segment_code: str | None = None) -> list[dict[str, Any]]:
        sql, params = "SELECT * FROM construction_claims", []
        sql, params = self._apply_scope(sql, params, plan_id, segment_code)
        with closing_db() as db:
            return ledger_store.fetch_all(db, sql + " ORDER BY id", tuple(params))

    def voucher_trail(self, voucher_no: str) -> dict[str, Any] | None:
        """按凭证号查回原确认：凭证、来源申请、预审快照、关联施工单一并返回。"""
        with closing_db() as db:
            voucher = ledger_store.fetch_one(
                db, "SELECT * FROM segment_vouchers WHERE voucher_no=?", (voucher_no,))
            if voucher is None:
                return None
            application = ledger_store.fetch_one(
                db, "SELECT * FROM segment_applications WHERE id=?",
                (voucher["application_id"],))
            prechecks = ledger_store.fetch_all(
                db,
                "SELECT * FROM plan_prechecks WHERE plan_id=? AND segment_code=? "
                "AND voucher_nos_json LIKE ? ORDER BY id",
                (voucher["plan_id"], voucher["segment_code"], f'%"{voucher_no}"%'),
            )
            claims = ledger_store.fetch_all(
                db,
                "SELECT * FROM construction_claims WHERE plan_id=? AND segment_code=? "
                "AND source_voucher_nos_json LIKE ? ORDER BY id",
                (voucher["plan_id"], voucher["segment_code"], f'%"{voucher_no}"%'),
            )
            return {"voucher": voucher, "application": application,
                    "prechecks": prechecks, "claims": claims}

    # ------------------------------------------------------------------ #
    # 内部工具
    # ------------------------------------------------------------------ #
    @staticmethod
    def _apply_scope(sql: str, params: list[Any], plan_id: int | None,
                     segment_code: str | None) -> tuple[str, list[Any]]:
        if plan_id is not None:
            sql += " WHERE plan_id=?"
            params.append(plan_id)
        if segment_code:
            sql += " WHERE" if "WHERE" not in sql else " AND"
            sql += " segment_code=?"
            params.append(segment_code)
        return sql, params

    def _vouchers_covering(self, db: sqlite3.Connection, plan_id: int,
                           segment_code: str, interval: Interval) -> list[str]:
        start, end = interval
        vouchers = self._active_vouchers(db, plan_id, segment_code)
        return [
            v["voucher_no"] for v in vouchers
            if v["start_meter"] <= start and v["end_meter"] >= end
        ]

    def _validate_plan_and_interval(self, payload: dict[str, Any]) -> str | None:
        try:
            plan_id = int(payload["plan_id"])
            start, end = float(payload["start_meter"]), float(payload["end_meter"])
        except (KeyError, TypeError, ValueError):
            return "plan_id、start_meter、end_meter 必须是数字"
        if not str(payload.get("segment_code") or "").strip():
            return "缺少工段编号 segment_code"
        interval_error = validate_interval(start, end)
        if interval_error:
            return interval_error
        return self._plan_exists_error(plan_id)

    @staticmethod
    def _plan_exists_error(plan_id: int) -> str | None:
        if store.find("remedy_plan", plan_id) is None:
            return f"修复方案 {plan_id} 不存在或已归档"
        return None

    @staticmethod
    def _next_voucher_no(db: sqlite3.Connection) -> str:
        row = db.execute("SELECT COUNT(*) AS n FROM segment_vouchers").fetchone()
        return f"{VOUCHER_NO_PREFIX}-{row['n'] + 1:06d}"

    @staticmethod
    def _next_claim_no(db: sqlite3.Connection) -> str:
        row = db.execute("SELECT COUNT(*) AS n FROM construction_claims").fetchone()
        return f"{CLAIM_NO_PREFIX}-{row['n'] + 1:06d}"


class LedgerError(RuntimeError):
    pass


def _utc_now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def closing_db():
    from contextlib import closing
    return closing(ledger_store.connect())


segment_ledger_service = SegmentLedgerService()
