"""并发压力测试：多线程交叉提交、确认、重放，验证写锁串行化与幂等。

场景：
- 8 个线程同时为同一方案/工段提交并确认互相重叠的区间申请
- 另外 4 个线程同时重放同一个确认幂等键
- 另起 8 个线程并发领取施工单，验证占用范围不会同时发给两个班组
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import uuid

_tmp = tempfile.mkdtemp(prefix="segment-ledger-concurrent-")
os.environ["WORKBENCH_DB"] = os.path.join(_tmp, "workbench.sqlite3")
os.environ["SEGMENT_LEDGER_DB"] = os.path.join(_tmp, "ledger.sqlite3")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from app.segment_ledger.service import segment_ledger_service as svc  # noqa: E402

PLAN_ID = 1
SEGMENT = "CONCURRENT-SEG"
errors: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    mark = "✅" if condition else "❌"
    print(f"  {mark} {name} {detail}")
    if not condition:
        errors.append(name)


def worker_submit_confirm(index: int) -> None:
    try:
        # 每个区间 10 米，起点错开 2 米，全部互相重叠，并集应为 [0, 24)
        start = index * 2
        submit_key = f"submit-{index}"
        app, err = svc.submit_application({
            "plan_id": PLAN_ID, "segment_code": SEGMENT,
            "start_meter": start, "end_meter": start + 10,
            "leader": f"负责人{index}", "source_page": f"页面{index}",
            "idempotency_key": submit_key,
        })
        if err:
            errors.append(f"submit {index}: {err}")
            return
        confirm_key = f"confirm-{index}"
        result, err = svc.confirm_application(app["application"]["id"], confirm_key)
        if err:
            errors.append(f"confirm {index}: {err}")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"worker {index} 异常: {exc!r}")


def worker_replay_same_key(index: int) -> None:
    try:
        # 所有线程使用同一个幂等键，最终只能有一条申请
        app, err = svc.submit_application({
            "plan_id": PLAN_ID, "segment_code": "REPLAY-SEG",
            "start_meter": 0, "end_meter": 7, "leader": "重放负责人",
            "source_page": f"页面{index}", "idempotency_key": "shared-replay-key",
        })
        if err:
            errors.append(f"replay submit {index}: {err}")
            return
        ids.append(app["application"]["id"])
    except Exception as exc:  # noqa: BLE001
        errors.append(f"replay worker {index} 异常: {exc!r}")


ids: list[int] = []


def worker_claim(index: int) -> None:
    try:
        claim, err = svc.claim_work_order({
            "plan_id": PLAN_ID, "segment_code": SEGMENT,
            "start_meter": 0, "end_meter": 5, "team": f"班组{index}",
            "idempotency_key": f"claim-{index}-{uuid.uuid4().hex}",
        })
        if claim is not None:
            claimed_teams.append(claim["claim"]["team"])
        elif "可领取范围" not in err:
            errors.append(f"claim {index} 意外错误: {err}")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"claim worker {index} 异常: {exc!r}")


claimed_teams: list[str] = []


def main() -> int:
    print("\n[C1] 8 线程并发提交+确认重叠区间（无数据库锁错误）")
    threads = [threading.Thread(target=worker_submit_confirm, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    check("并发过程无异常", not errors, str(errors))

    applications = svc.list_applications(PLAN_ID, SEGMENT)
    vouchers = svc.list_vouchers(PLAN_ID, SEGMENT, include_revoked=False)
    check("8 份申请全部落库且仅落一次", len(applications) == 8, str(len(applications)))
    check("8 张凭证全部生成且不重复", len(vouchers) == 8, str(len(vouchers)))

    progress = svc.effective_progress(PLAN_ID, SEGMENT)
    # 区间 [0,10) [2,12) ... [14,24) 的并集 = [0,24)，长度 24，而非 8*10=80
    check("重叠区间按并集计算为 24m，绝不累加成 80m",
          progress["effective_length"] == 24, str(progress["effective_length"]))
    check("并集区间为单一连续段 [0,24)",
          progress["effective_intervals"] == [[0, 24]],
          str(progress["effective_intervals"]))

    print("\n[C2] 4 线程使用同一幂等键并发提交，只允许一条申请")
    replay_threads = [threading.Thread(target=worker_replay_same_key, args=(i,)) for i in range(4)]
    for t in replay_threads:
        t.start()
    for t in replay_threads:
        t.join()
    replay_apps = svc.list_applications(PLAN_ID, "REPLAY-SEG")
    check("同幂等键并发只生成一条申请", len(replay_apps) == 1, str(len(replay_apps)))
    check("所有线程拿到同一个申请 id", len(set(ids)) == 1 and len(ids) == 4, str(ids))

    print("\n[C3] 冲突全部核验后，8 线程并发领取同一 5m 区间，只能一个班组成功")
    voucher_nos = [v["voucher_no"] for v in vouchers]
    res, err = svc.resolve_overlap(voucher_nos, "resolve-concurrent")
    check("重叠核验成功", res is not None, str(err))
    claim_threads = [threading.Thread(target=worker_claim, args=(i,)) for i in range(8)]
    for t in claim_threads:
        t.start()
    for t in claim_threads:
        t.join()
    check("同一区间只有一个班组领取成功", len(claimed_teams) == 1, str(claimed_teams))
    check("并发过程仍无异常", not errors, str(errors))
    remaining = svc.claimable(PLAN_ID, SEGMENT)
    # 已占用 [0,5)，剩余可领取 = [5,24)，长度 19
    check("占用后剩余可领取长度为 19m",
          remaining["claimable_length"] == 19, str(remaining["claimable_intervals"]))

    print(f"\n结果：{'全部通过' if not errors else f'失败 {len(errors)} 项'}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
