"""工段确认凭证台账端到端场景测试（无需第三方依赖，直接调用领域服务）。

覆盖需求：
1. 同一工段两份申请 0-20m / 5-20m，5m 重叠 → 有效长度并集 30m，不重复计
2. 一份未确认时发起完结预审 → 未核实区间挡住，不能记为已完工
3. 确认后预审通过；其他方案/工段不参与本次累计
4. 已确认区间可先领取下一段，占用范围不能重复发给第二个班组
5. 在途冲突未处理清楚 → 原确认号随施工单退回，区间恢复可领取
6. 回执丢失/回包重放 → 幂等返回原凭证，20m 不会累加成 40m
7. 已结案历史阶段可查原长度与来源凭证
8. 方案完结必须依据通过预审的凭证，通用动作绕过被拦截
9. 凭证区间重叠冲突未核验时预审不通过，核验后按并集 30m 复算
"""
from __future__ import annotations

import os
import sys
import tempfile
import uuid

# 必须在导入应用之前指定独立的测试数据库，避免污染 runtime 下的开发库。
_tmp = tempfile.mkdtemp(prefix="segment-ledger-test-")
os.environ["WORKBENCH_DB"] = os.path.join(_tmp, "workbench.sqlite3")
os.environ["SEGMENT_LEDGER_DB"] = os.path.join(_tmp, "ledger.sqlite3")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from app.segment_ledger.service import segment_ledger_service as svc  # noqa: E402
from app.services import service_for  # noqa: E402
from app.store import store  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        print(f"  ❌ {name} {detail}")


def key() -> str:
    return uuid.uuid4().hex


def main() -> int:
    plan_id = 1          # 种子数据中 REMEDY-001，状态「实施中」
    other_plan_id = 2   # REMEDY-002，验证跨方案隔离
    segment = "K1+000-K1+035"

    print("\n[1] 两个负责人从不同页面提交 20m 和 15m 完成申请（5m 重叠）")
    app_a, err = svc.submit_application({
        "plan_id": plan_id, "segment_code": segment,
        "start_meter": 0, "end_meter": 20, "leader": "负责人甲",
        "source_page": "施工进展页", "idempotency_key": key(),
    })
    app_b, err = svc.submit_application({
        "plan_id": plan_id, "segment_code": segment,
        "start_meter": 15, "end_meter": 30, "leader": "负责人乙",
        "source_page": "移动端报验页", "idempotency_key": key(),
    })
    check("两份申请均登记成功", app_a is not None and app_b is not None, str(err))
    check("申请初始状态为待确认",
          app_a["application"]["status"] == "待确认"
          and app_b["application"]["status"] == "待确认")
    id_a, id_b = app_a["application"]["id"], app_b["application"]["id"]

    print("\n[2] 一份尚未确认时发起完结预审")
    pre1 = svc.precheck(plan_id, segment)
    check("预审不通过", pre1["passed"] is False)
    check("未核实区间不能记为已完工",
          any("未确认" in b for b in pre1["blockers"]), str(pre1["blockers"]))
    check("有效长度此时为 0", pre1["effective_progress"]["effective_length"] == 0)

    print("\n[3] 确认第一份申请，生成明确凭证号；预审期间可单独开展下一段")
    cfm_key_a = key()
    cfm_a, err = svc.confirm_application(id_a, cfm_key_a)
    check("第一份确认成功并生成凭证号", cfm_a is not None and cfm_a["voucher"]["voucher_no"])
    voucher_no_a = cfm_a["voucher"]["voucher_no"]
    progress = svc.effective_progress(plan_id, segment)
    check("已确认 20m 可单独复算", progress["effective_length"] == 20,
          str(progress["effective_length"]))
    check("仍有 1 份待确认", progress["pending_count"] == 1)

    pre2 = svc.precheck(plan_id, segment)
    check("存在未确认申请时预审仍不通过", pre2["passed"] is False)

    print("\n[4] 回执重放：同一确认请求/申请重发，不能把 20m 累加成 40m")
    replay_a, err = svc.confirm_application(id_a, cfm_key_a)
    check("幂等键重放返回原凭证", replay_a["replayed"] is True
          and replay_a["voucher"]["voucher_no"] == voucher_no_a)
    progress = svc.effective_progress(plan_id, segment)
    check("有效长度仍是 20m 而非 40m", progress["effective_length"] == 20,
          str(progress["effective_length"]))
    check("凭证没有重复生成", progress["confirmed_count"] == 1)

    print("\n[5] 预审页先为后续施工领取当前可开区间（20m）")
    claim1, err = svc.claim_work_order({
        "plan_id": plan_id, "segment_code": segment,
        "start_meter": 0, "end_meter": 20, "team": "一班",
        "idempotency_key": key(),
    })
    check("一班成功领取 0-20m", claim1 is not None, str(err))
    check("施工单记录来源凭证号",
          voucher_no_a in claim1["claim"]["source_voucher_nos"])

    print("\n[6] 占用范围不得重复发给第二个班组")
    claim_dup, err = svc.claim_work_order({
        "plan_id": plan_id, "segment_code": segment,
        "start_meter": 0, "end_meter": 10, "team": "二班",
        "idempotency_key": key(),
    })
    check("重复领取被拒绝", claim_dup is None and "可领取范围" in err, str(err))
    claim1_replay, err = svc.claim_work_order({
        "plan_id": plan_id, "segment_code": segment,
        "start_meter": 0, "end_meter": 20, "team": "一班",
        "idempotency_key": claim1["claim"]["idempotency_key"],
    })
    check("领取回执重放返回原施工单",
          claim1_replay["replayed"] is True
          and claim1_replay["claim"]["claim_no"] == claim1["claim"]["claim_no"])
    check("重放后可领取区间仍为空",
          claim1_replay["claimable_after"]["claimable_length"] == 0)

    print("\n[7] 在途冲突未处理清楚：原确认号转回可领取的施工单")
    return_key = key()
    ret, err = svc.return_work_order(claim1["claim"]["id"], "在途冲突待核验", return_key)
    check("施工单退回成功", ret is not None and ret["claim"]["status"] == "已退回", str(err))
    check("退回后 0-20m 恢复可领取",
          ret["claimable_after"]["claimable_intervals"] == [[0, 20]],
          str(ret["claimable_after"]["claimable_intervals"]))
    ret_replay, err = svc.return_work_order(claim1["claim"]["id"], "在途冲突待核验",
                                            return_key)
    check("退回接口同样幂等可重入",
          ret_replay is not None and ret_replay.get("replayed") is True)

    print("\n[8] 确认第二份申请，两份凭证覆盖同一个 5m 位置 → 冲突标记")
    cfm_b, err = svc.confirm_application(id_b, key())
    check("第二份确认成功", cfm_b is not None, str(err))
    check("重叠凭证被打上冲突标记", cfm_b["overlap"] is True
          and cfm_b["voucher"]["conflict_flag"] == 1)
    voucher_no_b = cfm_b["voucher"]["voucher_no"]
    progress = svc.effective_progress(plan_id, segment)
    check("重叠 5m 只算一次，有效长度 = 30m", progress["effective_length"] == 30,
          str(progress["effective_length"]))
    check("有效区间为并集 [0,20)∪[15,30)=[0,30)",
          progress["effective_intervals"] == [[0, 30]],
          str(progress["effective_intervals"]))

    print("\n[9] 冲突未核验时完结预审仍被挡住")
    pre3 = svc.precheck(plan_id, segment)
    check("预审不通过", pre3["passed"] is False)
    check("阻塞原因是重叠在途冲突",
          any("重叠" in b for b in pre3["blockers"]), str(pre3["blockers"]))

    print("\n[10] 办理重叠核验（两份均有效，不撤销），再预审")
    res, err = svc.resolve_overlap([voucher_no_a, voucher_no_b], key())
    check("重叠核验完成", res is not None, str(err))
    check("核验后有效长度仍为 30m",
          res["effective_progress"]["effective_length"] == 30)
    pre4 = svc.precheck(plan_id, segment)
    check("预审通过", pre4["passed"] is True, str(pre4["blockers"]))
    check("预审快照记录 30m 与凭证来源",
          pre4["precheck"]["effective_length"] == 30
          and set(pre4["precheck"]["voucher_nos"]) == {voucher_no_a, voucher_no_b})

    print("\n[11] 核验后可领取区间为完整 0-30m，已退回的不影响重新派发")
    claimable = svc.claimable(plan_id, segment)
    check("可领取长度 30m（并集口径）", claimable["claimable_length"] == 30,
          str(claimable))
    claim2, err = svc.claim_work_order({
        "plan_id": plan_id, "segment_code": segment,
        "start_meter": 0, "end_meter": 20, "team": "三班", "idempotency_key": key(),
    })
    check("三班领取 0-20m 成功", claim2 is not None, str(err))
    claim3, err = svc.claim_work_order({
        "plan_id": plan_id, "segment_code": segment,
        "start_meter": 10, "end_meter": 15, "team": "四班", "idempotency_key": key(),
    })
    check("已领取部分不能重复交给另一个班组", claim3 is None)
    # 剩余可领取区间应为 [20,30)：重叠核验后 15-30 的凭证仍然有效
    claim4, err = svc.claim_work_order({
        "plan_id": plan_id, "segment_code": segment,
        "start_meter": 20, "end_meter": 30, "team": "四班", "idempotency_key": key(),
    })
    check("未占用的 20-30m 可派给四班", claim4 is not None, str(err))
    check("两班来源凭证都可追溯",
          set(claim4["claim"]["source_voucher_nos"]) == {voucher_no_b})

    print("\n[12] 其他施工方案/工段长度不同，不参与本次累计")
    other, err = svc.submit_application({
        "plan_id": other_plan_id, "segment_code": segment,
        "start_meter": 0, "end_meter": 99, "leader": "其他方案负责人",
        "source_page": "其他方案页", "idempotency_key": key(),
    })
    svc.confirm_application(other["application"]["id"], key())
    progress_other = svc.effective_progress(other_plan_id, segment)
    progress_main = svc.effective_progress(plan_id, segment)
    check("其他方案独立累计 99m", progress_other["effective_length"] == 99)
    check("本方案仍为 30m", progress_main["effective_length"] == 30)
    other_segment = svc.effective_progress(plan_id, "ANOTHER-SEGMENT")
    check("其他工段不参与累计（0m）", other_segment["effective_length"] == 0)

    print("\n[13] 方案完结：没有凭证不能完结，凭证齐备才允许")
    plan_service = service_for("remedy_plan")
    blocked, message = plan_service.run_action(plan_id, "方案调整")
    check("通用完结动作在无完结标记时被拦截", blocked is None and "凭证" in message, message)

    no_evidence, err = svc.close_plan(plan_id, ["ANOTHER-SEGMENT"], key())
    check("缺少预审的工段不能完结", no_evidence is None and "预审" in err, str(err))
    close_key = key()
    closed, err = svc.close_plan(plan_id, [segment], close_key)
    check("依据凭证办理完结成功", closed is not None, str(err))
    check("方案状态已置为已完结",
          store.find("remedy_plan", plan_id)["status"] == "已完结")
    close_replay, err = svc.close_plan(plan_id, [segment], close_key)
    check("完结接口幂等可重入",
          close_replay is not None and close_replay.get("replayed") is True, str(err))

    print("\n[14] 已结案历史阶段可查原长度和来源凭证")
    trail = svc.voucher_trail(voucher_no_a)
    check("凭证链路可查回原确认",
          trail is not None and trail["application"]["id"] == id_a
          and trail["voucher"]["voucher_no"] == voucher_no_a)
    check("历史预审快照保留 30m",
          any(p["effective_length"] == 30 for p in trail["prechecks"]))
    check("关联施工单可追溯", len(trail["claims"]) >= 2)
    prechecks = svc.list_prechecks(plan_id, segment)
    check("历次预审留痕（含早期不通过记录）",
          len(prechecks) >= 4 and prechecks[-1]["passed"] == 0)

    print("\n[15] 撤销重复申报凭证的核验路径（并集口径仍然正确）")
    plan3 = 3
    seg3 = "SEG-3"
    x, ex = svc.submit_application({"plan_id": plan3, "segment_code": seg3,
                                   "start_meter": 0, "end_meter": 10, "leader": "甲",
                                   "idempotency_key": key()})
    y, ey = svc.submit_application({"plan_id": plan3, "segment_code": seg3,
                                   "start_meter": 2, "end_meter": 8, "leader": "乙",
                                   "idempotency_key": key()})
    check("plan3 两份申请登记成功", x is not None and y is not None, f"{ex} / {ey}")
    cx, cex = svc.confirm_application(x["application"]["id"], key())
    cy, cey = svc.confirm_application(y["application"]["id"], key())
    check("plan3 两份申请均可确认", cx is not None and cy is not None, f"{cex} / {cey}")
    vx, vy = cx["voucher"]["voucher_no"], cy["voucher"]["voucher_no"]
    res3, err = svc.resolve_overlap([vx, vy], key(), revoke=[vy])
    check("撤销重复凭证成功", res3 is not None, str(err))
    check("撤销后有效长度按剩余凭证 10m 计算",
          res3["effective_progress"]["effective_length"] == 10)
    revoked = [v for v in svc.list_vouchers(plan3, seg3) if v["voucher_no"] == vy][0]
    check("被撤销凭证保留台账可查", revoked["revoked"] == 1)
    check("默认复算不含已撤销凭证",
          svc.effective_progress(plan3, seg3)["voucher_nos"] == [vx])

    print(f"\n结果：通过 {PASS} 项，失败 {FAIL} 项")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
