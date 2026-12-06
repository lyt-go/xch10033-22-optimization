/**
 * 工段确认凭证台账接口封装。
 * 所有写操作都带幂等键，重放同一业务请求时后端返回首次结果，不重复入账。
 */
import { request } from './client'

const BASE = '/api/segment-ledger'

async function postJson<T>(path: string, body: Record<string, unknown>): Promise<T> {
  const response = await request(`${BASE}${path}`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
  const payload = await response.json()
  if (!response.ok) {
    throw new Error(payload?.detail ?? `接口返回 ${response.status}`)
  }
  return payload as T
}

async function getJson<T>(path: string): Promise<T> {
  const response = await request(`${BASE}${path}`)
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}))
    throw new Error(payload?.detail ?? `接口返回 ${response.status}`)
  }
  return (await response.json()) as T
}

/** 生成一次性幂等键：回执丢失重发时，后端据此识别为同一笔业务。 */
export function idempotencyKey(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
    return crypto.randomUUID().replace(/-/g, '')
  }
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`
}

export type ApplicationPayload = {
  plan_id: number
  segment_code: string
  start_meter: number
  end_meter: number
  leader: string
  source_page?: string
  idempotency_key: string
}

export const segmentLedgerApi = {
  listApplications: (planId?: number, segment?: string) =>
    getJson<{ items: SegmentApplication[] }>(
      `/applications?${buildScope(planId, segment)}`,
    ),
  listVouchers: (planId?: number, segment?: string) =>
    getJson<{ items: SegmentVoucher[] }>(
      `/vouchers?${buildScope(planId, segment)}`,
    ),
  listPrechecks: (planId?: number, segment?: string) =>
    getJson<{ items: PrecheckSnapshot[] }>(
      `/prechecks?${buildScope(planId, segment)}`,
    ),
  listWorkOrders: (planId?: number, segment?: string) =>
    getJson<{ items: WorkOrder[] }>(
      `/work-orders?${buildScope(planId, segment)}`,
    ),
  effectiveProgress: (planId: number, segment: string) =>
    getJson<EffectiveProgress>(
      `/plans/${planId}/segments/${encodeURIComponent(segment)}/effective-progress`,
    ),
  claimable: (planId: number, segment: string) =>
    getJson<ClaimableRanges>(
      `/plans/${planId}/segments/${encodeURIComponent(segment)}/claimable`,
    ),
  voucherTrail: (voucherNo: string) =>
    getJson<VoucherTrail>(`/vouchers/${encodeURIComponent(voucherNo)}/trail`),

  submitApplication: (payload: ApplicationPayload) =>
    postJson<{ application: SegmentApplication; replayed: boolean }>(
      '/applications', payload,
    ),
  confirmApplication: (applicationId: number, key: string) =>
    postJson<{ application: SegmentApplication; voucher: SegmentVoucher; replayed: boolean; overlap: boolean }>(
      `/applications/${applicationId}/confirm`, { idempotency_key: key },
    ),
  resolveOverlap: (voucherNos: string[], key: string, revoke: string[] = []) =>
    postJson<{ resolved_voucher_nos: string[]; revoked_voucher_nos: string[]; effective_progress: EffectiveProgress }>(
      '/overlap-resolutions', { voucher_nos: voucherNos, revoke, idempotency_key: key },
    ),
  precheck: (planId: number, segment: string) =>
    postJson<PrecheckResult>(
      `/prechecks?plan_id=${planId}&segment_code=${encodeURIComponent(segment)}`,
      {},
    ),
  closePlan: (planId: number, segmentCodes: string[], key: string) =>
    postJson<{ plan: { id: number; status: string }; segments: unknown[]; replayed?: boolean }>(
      `/plans/${planId}/close`, { segment_codes: segmentCodes, idempotency_key: key },
    ),
  claimWorkOrder: (payload: {
    plan_id: number; segment_code: string; start_meter: number; end_meter: number;
    team: string; idempotency_key: string
  }) =>
    postJson<{ claim: WorkOrder; claimable_after: ClaimableRanges }>('/work-orders', payload),
  returnWorkOrder: (claimId: number, reason: string, key: string) =>
    postJson<{ claim: WorkOrder; claimable_after: ClaimableRanges }>(
      `/work-orders/${claimId}/return`, { reason, idempotency_key: key },
    ),
}

function buildScope(planId?: number, segment?: string): string {
  const params = new URLSearchParams()
  if (planId !== undefined) params.set('plan_id', String(planId))
  if (segment) params.set('segment_code', segment)
  return params.toString()
}

export type SegmentApplication = {
  id: number
  plan_id: number
  plan_code: string
  segment_code: string
  start_meter: number
  end_meter: number
  length_meter: number
  leader: string
  source_page: string
  idempotency_key: string
  status: string
  voucher_id: number | null
  created_at: string
  confirmed_at: string | null
}

export type SegmentVoucher = {
  id: number
  voucher_no: string
  application_id: number
  plan_id: number
  plan_code: string
  segment_code: string
  start_meter: number
  end_meter: number
  leader: string
  conflict_flag: number
  conflict_resolved: number
  revoked: number
  revoke_reason: string
  created_at: string
}

export type PrecheckSnapshot = {
  id: number
  plan_id: number
  plan_code: string
  segment_code: string
  effective_length: number
  confirmed_length: number
  pending_count: number
  unresolved_conflict_count: number
  passed: number
  intervals: [number, number][]
  voucher_nos: string[]
  blockers: string[]
  created_at: string
}

export type PrecheckResult = {
  ok: boolean
  passed: boolean
  blockers: string[]
  precheck: PrecheckSnapshot
  effective_progress?: EffectiveProgress
  claimable?: ClaimableRanges
}

export type WorkOrder = {
  id: number
  claim_no: string
  plan_id: number
  plan_code: string
  segment_code: string
  team: string
  start_meter: number
  end_meter: number
  source_voucher_nos: string[]
  status: string
  return_reason: string
  idempotency_key: string
  created_at: string
  returned_at: string | null
}

export type EffectiveProgress = {
  plan_id: number
  plan_code: string
  segment_code: string
  effective_intervals: [number, number][]
  effective_length: number
  confirmed_count: number
  voucher_nos: string[]
  pending_count: number
  pending_intervals: [number, number][]
  unresolved_conflict_count: number
  unresolved_conflict_voucher_nos: string[]
}

export type ClaimableRanges = {
  plan_id: number
  plan_code: string
  segment_code: string
  confirmed_intervals: [number, number][]
  occupied_intervals: [number, number][]
  claimable_intervals: [number, number][]
  claimable_length: number
  active_claim_nos: string[]
}

export type VoucherTrail = {
  voucher: SegmentVoucher
  application: SegmentApplication
  prechecks: PrecheckSnapshot[]
  claims: WorkOrder[]
}
