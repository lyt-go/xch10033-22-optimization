<template>
  <section class="page" data-module="segment_ledger">
    <header class="page-head">
      <div>
        <h2>工段确认凭证台账</h2>
        <p class="page-desc">
          分段施工量以米数区间入账：完成申请确认后生成明确凭证号；同一工段重叠区间按并集复算，
          只算一次；完结预审只认凭证，未确认/未核验区间不计入已完工；施工单领取即占用，不可重复派发。
        </p>
      </div>
    </header>

    <div class="filter-bar">
      <label class="filter-item"><span>方案 ID</span>
        <input v-model.number="scope.planId" data-testid="scope-plan" type="number" min="1" />
      </label>
      <label class="filter-item"><span>工段编号</span>
        <input v-model="scope.segment" data-testid="scope-segment" placeholder="如 K1+000-K1+030" />
      </label>
      <button class="btn" data-testid="scope-query" type="button" @click="reloadAll">刷新台账</button>
      <button class="btn ghost" type="button" @click="recompute">复算有效长度 / 可领取区间</button>
    </div>

    <div v-if="progress" class="stat-row">
      <article class="stat-card">
        <span class="stat-label">有效长度（区间并集，米）</span>
        <strong class="stat-value" data-testid="effective-length">{{ progress.effective_length }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">有效凭证数</span>
        <strong class="stat-value">{{ progress.confirmed_count }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">待确认申请</span>
        <strong class="stat-value" :class="{ 'error-text': progress.pending_count }">
          {{ progress.pending_count }}
        </strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">未核验重叠冲突</span>
        <strong class="stat-value" :class="{ 'error-text': progress.unresolved_conflict_count }">
          {{ progress.unresolved_conflict_count }}
        </strong>
      </article>
      <article v-if="claimable" class="stat-card">
        <span class="stat-label">当前可领取长度（米）</span>
        <strong class="stat-value" data-testid="claimable-length">{{ claimable.claimable_length }}</strong>
      </article>
    </div>

    <nav class="tab-bar">
      <button
        v-for="tab in tabs" :key="tab.key" class="tab-btn"
        :class="{ active: activeTab === tab.key }" type="button"
        @click="activeTab = tab.key"
      >{{ tab.label }}</button>
    </nav>

    <p v-if="message" class="page-foot" :class="{ 'error-text': message.isError }">{{ message.text }}</p>

    <!-- 完成申请 -->
    <div v-show="activeTab === 'applications'">
      <form class="analysis-form" @submit.prevent="submitApplication">
        <label><span>方案 ID</span><input v-model.number="form.plan_id" type="number" required /></label>
        <label><span>工段编号</span><input v-model="form.segment_code" required /></label>
        <label><span>起始米</span><input v-model.number="form.start_meter" type="number" required /></label>
        <label><span>结束米</span><input v-model.number="form.end_meter" type="number" required /></label>
        <label><span>负责人</span><input v-model="form.leader" required /></label>
        <label><span>来源页面</span><input v-model="form.source_page" placeholder="施工进展页/移动端" /></label>
        <button class="btn primary" type="submit">提交完成申请</button>
      </form>
      <div class="table-scroll"><table class="data-table">
        <thead><tr>
          <th>ID</th><th>方案</th><th>工段</th><th>区间(米)</th><th>长度</th>
          <th>负责人</th><th>来源页面</th><th>状态</th><th>凭证号</th><th>操作</th>
        </tr></thead>
        <tbody>
          <tr v-for="row in applications" :key="row.id" :data-status="row.status">
            <td>{{ row.id }}</td><td>{{ row.plan_code }}</td><td>{{ row.segment_code }}</td>
            <td>[{{ row.start_meter }}, {{ row.end_meter }})</td><td>{{ row.length_meter }}</td>
            <td>{{ row.leader }}</td><td>{{ row.source_page || '—' }}</td>
            <td>{{ row.status }}</td><td>{{ voucherNoOf(row) }}</td>
            <td class="row-actions">
              <button v-if="row.status === '待确认'" class="link" type="button"
                      @click="confirmApplication(row)">确认并生成凭证</button>
              <span v-else class="page-foot">已确认，可在凭证页查回</span>
            </td>
          </tr>
          <tr v-if="!applications.length"><td colspan="10" class="empty-state">暂无完成申请</td></tr>
        </tbody>
      </table></div>
    </div>

    <!-- 确认凭证 -->
    <div v-show="activeTab === 'vouchers'">
      <form class="analysis-form" @submit.prevent="resolveOverlap">
        <label><span>冲突凭证号（逗号分隔）</span>
          <input v-model="overlapForm.voucher_nos" placeholder="SEG-CFM-000001,SEG-CFM-000002" style="min-width:280px" />
        </label>
        <label><span>撤销凭证号（可选）</span>
          <input v-model="overlapForm.revoke" placeholder="重复申报才填" />
        </label>
        <button class="btn primary" type="button" @click="resolveOverlap">办理重叠核验</button>
      </form>
      <div class="table-scroll"><table class="data-table">
        <thead><tr>
          <th>凭证号</th><th>方案</th><th>工段</th><th>区间(米)</th><th>负责人</th>
          <th>重叠冲突</th><th>核验状态</th><th>凭证状态</th><th>来源链路</th>
        </tr></thead>
        <tbody>
          <tr v-for="row in vouchers" :key="row.id" :data-voucher="row.voucher_no">
            <td>{{ row.voucher_no }}</td><td>{{ row.plan_code }}</td><td>{{ row.segment_code }}</td>
            <td>[{{ row.start_meter }}, {{ row.end_meter }})</td><td>{{ row.leader }}</td>
            <td :class="{ 'error-text': row.conflict_flag && !row.conflict_resolved }">
              {{ row.conflict_flag ? (row.conflict_resolved ? '冲突已核验' : '待核验') : '无' }}
            </td>
            <td>{{ row.conflict_resolved ? '已核验' : '未核验' }}</td>
            <td :class="{ 'error-text': row.revoked }">{{ row.revoked ? `已撤销：${row.revoke_reason}` : '有效' }}</td>
            <td class="row-actions">
              <button class="link" type="button" @click="showTrail(row.voucher_no)">查回原确认</button>
            </td>
          </tr>
          <tr v-if="!vouchers.length"><td colspan="9" class="empty-state">暂无确认凭证</td></tr>
        </tbody>
      </table></div>
      <div v-if="trail" class="modal-backdrop" @click.self="trail = null">
        <div class="modal">
          <h3>凭证 {{ trail.voucher.voucher_no }} 全链路</h3>
          <p>来源申请 #{{ trail.application.id }}（{{ trail.application.leader }}，
            [{{ trail.application.start_meter }}, {{ trail.application.end_meter }})），
            提交于 {{ trail.application.created_at }}</p>
          <p>关联预审 {{ trail.prechecks.length }} 次、施工单 {{ trail.claims.length }} 张：</p>
          <ul>
            <li v-for="p in trail.prechecks" :key="p.id">
              预审 #{{ p.id }}：{{ p.passed ? '通过' : '未通过' }}，有效长度 {{ p.effective_length }} 米
            </li>
            <li v-for="c in trail.claims" :key="c.id">
              施工单 {{ c.claim_no }}（{{ c.team }}，[{{ c.start_meter }}, {{ c.end_meter }})）：{{ c.status }}
            </li>
          </ul>
          <div class="page-actions"><button class="btn" type="button" @click="trail = null">关闭</button></div>
        </div>
      </div>
    </div>

    <!-- 完结预审 -->
    <div v-show="activeTab === 'prechecks'">
      <form class="analysis-form" @submit.prevent="runPrecheck">
        <label><span>方案 ID</span><input v-model.number="precheckForm.plan_id" type="number" required /></label>
        <label><span>工段编号</span><input v-model="precheckForm.segment_code" required /></label>
        <button class="btn primary" type="submit">发起完结预审</button>
        <button class="btn" type="button" @click="closePlan">依据通过凭证办理方案完结</button>
      </form>
      <div class="table-scroll"><table class="data-table">
        <thead><tr>
          <th>#</th><th>方案</th><th>工段</th><th>有效长度</th><th>待确认</th>
          <th>未核验冲突</th><th>结论</th><th>凭证来源</th><th>阻塞原因</th><th>时间</th>
        </tr></thead>
        <tbody>
          <tr v-for="row in prechecks" :key="row.id" :data-passed="row.passed">
            <td>{{ row.id }}</td><td>{{ row.plan_code }}</td><td>{{ row.segment_code }}</td>
            <td>{{ row.effective_length }}</td><td>{{ row.pending_count }}</td>
            <td>{{ row.unresolved_conflict_count }}</td>
            <td :class="row.passed ? '' : 'error-text'">{{ row.passed ? '通过' : '不通过' }}</td>
            <td>{{ row.voucher_nos.join('、') }}</td>
            <td>{{ row.blockers.join('；') || '—' }}</td><td>{{ row.created_at }}</td>
          </tr>
          <tr v-if="!prechecks.length"><td colspan="10" class="empty-state">暂无预审记录</td></tr>
        </tbody>
      </table></div>
    </div>

    <!-- 施工单 -->
    <div v-show="activeTab === 'workorders'">
      <form class="analysis-form" @submit.prevent="claimWorkOrder">
        <label><span>方案 ID</span><input v-model.number="claimForm.plan_id" type="number" required /></label>
        <label><span>工段编号</span><input v-model="claimForm.segment_code" required /></label>
        <label><span>起始米</span><input v-model.number="claimForm.start_meter" type="number" required /></label>
        <label><span>结束米</span><input v-model.number="claimForm.end_meter" type="number" required /></label>
        <label><span>施工班组</span><input v-model="claimForm.team" required /></label>
        <button class="btn primary" type="submit">领取施工单</button>
      </form>
      <p v-if="claimable" class="page-desc">
        当前可领取区间：{{ claimable.claimable_intervals.length ? formatIntervals(claimable.claimable_intervals) : '无（全部已占用或未确认）' }}
      </p>
      <div class="table-scroll"><table class="data-table">
        <thead><tr>
          <th>施工单号</th><th>方案</th><th>工段</th><th>占用区间(米)</th>
          <th>班组</th><th>来源凭证</th><th>状态</th><th>退回原因</th><th>操作</th>
        </tr></thead>
        <tbody>
          <tr v-for="row in workOrders" :key="row.id" :data-claim="row.claim_no">
            <td>{{ row.claim_no }}</td><td>{{ row.plan_code }}</td><td>{{ row.segment_code }}</td>
            <td>[{{ row.start_meter }}, {{ row.end_meter }})</td><td>{{ row.team }}</td>
            <td>{{ row.source_voucher_nos.join('、') }}</td>
            <td :class="{ 'error-text': row.status === '已退回' }">{{ row.status }}</td>
            <td>{{ row.return_reason || '—' }}</td>
            <td class="row-actions">
              <button v-if="row.status === '已领取'" class="link" type="button"
                      @click="returnWorkOrder(row)">在途冲突退回</button>
            </td>
          </tr>
          <tr v-if="!workOrders.length"><td colspan="9" class="empty-state">暂无施工单</td></tr>
        </tbody>
      </table></div>
    </div>

    <footer class="page-foot">
      <span>所有写操作携带一次性幂等键，回执重发返回首次结果，不会重复累计。</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'

import {
  idempotencyKey,
  segmentLedgerApi,
  type ClaimableRanges,
  type EffectiveProgress,
  type PrecheckSnapshot,
  type SegmentApplication,
  type SegmentVoucher,
  type VoucherTrail,
  type WorkOrder,
} from '@/api/segment-ledger'

const tabs = [
  { key: 'applications', label: '完成申请' },
  { key: 'vouchers', label: '确认凭证' },
  { key: 'prechecks', label: '完结预审' },
  { key: 'workorders', label: '施工单' },
] as const

const activeTab = ref<(typeof tabs)[number]['key']>('applications')
const scope = reactive({ planId: 1, segment: '' })
const applications = ref<SegmentApplication[]>([])
const vouchers = ref<SegmentVoucher[]>([])
const prechecks = ref<PrecheckSnapshot[]>([])
const workOrders = ref<WorkOrder[]>([])
const progress = ref<EffectiveProgress | null>(null)
const claimable = ref<ClaimableRanges | null>(null)
const trail = ref<VoucherTrail | null>(null)
const message = ref<{ text: string; isError: boolean } | null>(null)

const form = reactive({
  plan_id: 1, segment_code: '', start_meter: 0, end_meter: 20,
  leader: '', source_page: '',
})
const overlapForm = reactive({ voucher_nos: '', revoke: '' })
const precheckForm = reactive({ plan_id: 1, segment_code: '' })
const claimForm = reactive({
  plan_id: 1, segment_code: '', start_meter: 0, end_meter: 20, team: '',
})

function notify(text: string, isError = false) {
  message.value = { text, isError }
}

function voucherNoOf(row: SegmentApplication): string {
  const match = vouchers.value.find((v) => v.application_id === row.id)
  return match?.voucher_no ?? '—'
}

function formatIntervals(intervals: [number, number][]): string {
  return intervals.map(([start, end]) => `[${start}, ${end})`).join(' ∪ ')
}

async function reloadAll() {
  try {
    const [apps, vchs, checks, orders] = await Promise.all([
      segmentLedgerApi.listApplications(scope.planId || undefined, scope.segment || undefined),
      segmentLedgerApi.listVouchers(scope.planId || undefined, scope.segment || undefined),
      segmentLedgerApi.listPrechecks(scope.planId || undefined, scope.segment || undefined),
      segmentLedgerApi.listWorkOrders(scope.planId || undefined, scope.segment || undefined),
    ])
    applications.value = apps.items
    vouchers.value = vchs.items
    prechecks.value = checks.items
    workOrders.value = orders.items
    await recompute()
  } catch (error) {
    notify(error instanceof Error ? error.message : '台账读取失败', true)
  }
}

async function recompute() {
  if (!scope.planId || !scope.segment) {
    progress.value = null
    claimable.value = null
    return
  }
  try {
    progress.value = await segmentLedgerApi.effectiveProgress(scope.planId, scope.segment)
    claimable.value = await segmentLedgerApi.claimable(scope.planId, scope.segment)
  } catch (error) {
    notify(error instanceof Error ? error.message : '复算失败', true)
  }
}

async function submitApplication() {
  try {
    const result = await segmentLedgerApi.submitApplication({
      plan_id: Number(form.plan_id),
      segment_code: form.segment_code.trim(),
      start_meter: Number(form.start_meter),
      end_meter: Number(form.end_meter),
      leader: form.leader.trim(),
      source_page: form.source_page.trim(),
      idempotency_key: idempotencyKey(),
    })
    notify(result.replayed ? '回执重放：返回首次申请，未重复入账' : '完成申请已提交，等待确认')
    scope.planId = Number(form.plan_id)
    scope.segment = form.segment_code.trim()
    await reloadAll()
  } catch (error) {
    notify(error instanceof Error ? error.message : '提交失败', true)
  }
}

async function confirmApplication(row: SegmentApplication) {
  try {
    const result = await segmentLedgerApi.confirmApplication(row.id, idempotencyKey())
    notify(result.overlap
      ? `凭证 ${result.voucher.voucher_no} 已生成，但与既有凭证区间重叠，须先核验`
      : `凭证 ${result.voucher.voucher_no} 已生成`)
    await reloadAll()
  } catch (error) {
    notify(error instanceof Error ? error.message : '确认失败', true)
  }
}

async function resolveOverlap() {
  const nos = overlapForm.voucher_nos.split(',').map((item) => item.trim()).filter(Boolean)
  const revoke = overlapForm.revoke.split(',').map((item) => item.trim()).filter(Boolean)
  if (!nos.length) {
    notify('请填写需要核验的凭证号', true)
    return
  }
  try {
    const result = await segmentLedgerApi.resolveOverlap(nos, idempotencyKey(), revoke)
    notify(`重叠核验完成，当前有效长度 ${result.effective_progress.effective_length} 米`)
    await reloadAll()
  } catch (error) {
    notify(error instanceof Error ? error.message : '核验失败', true)
  }
}

async function runPrecheck() {
  try {
    const result = await segmentLedgerApi.precheck(
      Number(precheckForm.plan_id), precheckForm.segment_code.trim())
    scope.planId = Number(precheckForm.plan_id)
    scope.segment = precheckForm.segment_code.trim()
    notify(result.passed
      ? `预审通过，有效长度 ${result.precheck.effective_length} 米，可办理完结`
      : `预审未通过：${result.blockers.join('；')}`, !result.passed)
    await reloadAll()
  } catch (error) {
    notify(error instanceof Error ? error.message : '预审失败', true)
  }
}

async function closePlan() {
  if (!precheckForm.plan_id || !precheckForm.segment_code) {
    notify('请先填写方案 ID 与工段编号', true)
    return
  }
  try {
    const result = await segmentLedgerApi.closePlan(
      Number(precheckForm.plan_id), [precheckForm.segment_code.trim()], idempotencyKey())
    notify(`方案 ${result.plan.id} 已依据凭证完结（状态：${result.plan.status}）`)
    await reloadAll()
  } catch (error) {
    notify(error instanceof Error ? error.message : '完结失败', true)
  }
}

async function claimWorkOrder() {
  try {
    const result = await segmentLedgerApi.claimWorkOrder({
      plan_id: Number(claimForm.plan_id),
      segment_code: claimForm.segment_code.trim(),
      start_meter: Number(claimForm.start_meter),
      end_meter: Number(claimForm.end_meter),
      team: claimForm.team.trim(),
      idempotency_key: idempotencyKey(),
    })
    notify(`施工单 ${result.claim.claim_no} 已领取，剩余可领取 ${result.claimable_after.claimable_length} 米`)
    scope.planId = Number(claimForm.plan_id)
    scope.segment = claimForm.segment_code.trim()
    await reloadAll()
  } catch (error) {
    notify(error instanceof Error ? error.message : '领取失败', true)
  }
}

async function returnWorkOrder(row: WorkOrder) {
  try {
    const result = await segmentLedgerApi.returnWorkOrder(row.id, '在途冲突待核验', idempotencyKey())
    notify(`施工单 ${result.claim.claim_no} 已退回，区间恢复可领取`)
    await reloadAll()
  } catch (error) {
    notify(error instanceof Error ? error.message : '退回失败', true)
  }
}

async function showTrail(voucherNo: string) {
  try {
    trail.value = await segmentLedgerApi.voucherTrail(voucherNo)
  } catch (error) {
    notify(error instanceof Error ? error.message : '链路查询失败', true)
  }
}

onMounted(reloadAll)
</script>

<style scoped>
.tab-bar { display: flex; gap: 8px; margin: 12px 0; }
.tab-btn { border: 1px solid var(--border); background: #fff; border-radius: 6px; padding: 6px 14px; cursor: pointer; }
.tab-btn.active { background: var(--brand); border-color: var(--brand); color: #fff; }
.table-scroll { overflow-x: auto; }
</style>
