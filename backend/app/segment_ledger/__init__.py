"""工段确认凭证台账的持久层。

旧的 JSON 模块仓库（app.store）只保存每条记录的当前快照，无法表达
区间、凭证号、领取占用和幂等回执，因此台账使用独立的关系表：

- segment_applications  分段施工完成申请（含区间、幂等键、状态）
- segment_vouchers      工段确认凭证（申请确认后生成，带凭证号）
- plan_prechecks        方案完结预审快照（每次预审留痕，可复算）
- construction_claims   下一段施工单领取/退回记录（占用范围防重发）
- idempotency_keys      写接口幂等回执（回包恢复时原样返回，不重复入账）

所有写操作都在同一个 BEGIN IMMEDIATE 事务里完成“读取快照→校验→写入”，
SQLite 的写锁会把并发写串行化，从根上避免读不一致和重复累加。
"""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class SegmentLedgerStore:
    def __init__(self) -> None:
        default_path = Path("runtime/segment-ledger.sqlite3")
        self.path = Path(os.environ.get("SEGMENT_LEDGER_DB", default_path))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            self._create_tables(db)

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA busy_timeout = 15000")
        return db

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """串行化写事务：进入即拿写锁，全程使用同一连接的一致快照。"""
        db = self.connect()
        try:
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _create_tables(db: sqlite3.Connection) -> None:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS segment_applications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                plan_id INTEGER NOT NULL,
                plan_code TEXT NOT NULL,
                segment_code TEXT NOT NULL,
                start_meter REAL NOT NULL,
                end_meter REAL NOT NULL,
                length_meter REAL NOT NULL,
                leader TEXT NOT NULL,
                source_page TEXT NOT NULL DEFAULT '',
                idempotency_key TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT '待确认',
                voucher_id INTEGER,
                created_at TEXT NOT NULL,
                confirmed_at TEXT
            );

            CREATE TABLE IF NOT EXISTS segment_vouchers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                voucher_no TEXT NOT NULL UNIQUE,
                application_id INTEGER NOT NULL,
                plan_id INTEGER NOT NULL,
                plan_code TEXT NOT NULL,
                segment_code TEXT NOT NULL,
                start_meter REAL NOT NULL,
                end_meter REAL NOT NULL,
                leader TEXT NOT NULL,
                conflict_flag INTEGER NOT NULL DEFAULT 0,
                conflict_resolved INTEGER NOT NULL DEFAULT 0,
                revoked INTEGER NOT NULL DEFAULT 0,
                revoke_reason TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS plan_prechecks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                plan_id INTEGER NOT NULL,
                plan_code TEXT NOT NULL,
                segment_code TEXT NOT NULL,
                effective_length REAL NOT NULL,
                confirmed_length REAL NOT NULL,
                pending_count INTEGER NOT NULL,
                unresolved_conflict_count INTEGER NOT NULL,
                passed INTEGER NOT NULL,
                intervals_json TEXT NOT NULL,
                voucher_nos_json TEXT NOT NULL,
                blockers_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS construction_claims (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                claim_no TEXT NOT NULL UNIQUE,
                plan_id INTEGER NOT NULL,
                plan_code TEXT NOT NULL,
                segment_code TEXT NOT NULL,
                team TEXT NOT NULL,
                start_meter REAL NOT NULL,
                end_meter REAL NOT NULL,
                source_voucher_nos_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT '已领取',
                return_reason TEXT NOT NULL DEFAULT '',
                idempotency_key TEXT NOT NULL,
                created_at TEXT NOT NULL,
                returned_at TEXT
            );

            CREATE TABLE IF NOT EXISTS idempotency_keys (
                idempotency_key TEXT PRIMARY KEY,
                endpoint TEXT NOT NULL,
                response_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS plan_closure_markers (
                plan_id INTEGER PRIMARY KEY,
                idempotency_key TEXT NOT NULL,
                evidence_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE UNIQUE INDEX IF NOT EXISTS idx_applications_idem
                ON segment_applications(idempotency_key);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_claims_idem
                ON construction_claims(idempotency_key);
            """
        )

    # ---------- 通用映射 ----------
    @staticmethod
    def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        data = dict(row)
        for json_field in ("intervals_json", "voucher_nos_json", "blockers_json",
                           "source_voucher_nos_json"):
            if json_field in data and isinstance(data[json_field], str):
                data[json_field.removesuffix("_json")] = json.loads(data[json_field])
                del data[json_field]
        return data

    def fetch_all(self, db: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        return [self.row_to_dict(row) for row in db.execute(sql, params).fetchall()]

    def fetch_one(self, db: sqlite3.Connection, sql: str, params: tuple = ()) -> dict[str, Any] | None:
        return self.row_to_dict(db.execute(sql, params).fetchone())

    # ---------- 幂等回执 ----------
    def stored_response(self, db: sqlite3.Connection, key: str) -> dict[str, Any] | None:
        row = self.fetch_one(
            db, "SELECT response_json FROM idempotency_keys WHERE idempotency_key=?", (key,))
        return json.loads(row["response_json"]) if row else None

    def save_response(self, db: sqlite3.Connection, key: str, endpoint: str,
                      response: dict[str, Any]) -> None:
        db.execute(
            "INSERT OR IGNORE INTO idempotency_keys "
            "(idempotency_key, endpoint, response_json, created_at) VALUES (?,?,?,?)",
            (key, endpoint, json.dumps(response, ensure_ascii=False), _now()),
        )


ledger_store = SegmentLedgerStore()
