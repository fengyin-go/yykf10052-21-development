import { request } from './client'

export type RvRecord = Record<string, any>

export type RvPage<T = RvRecord> = {
  items: T[]
  total: number
  page: number
  size: number
  filters?: Record<string, string>
}

export type RvActionResult = {
  ok: boolean
  message: string
  entry?: RvRecord | null
  case?: RvRecord
  scope?: string[]
  can_issue_timestamp?: boolean
  timestamp_no?: string
  review_no?: string
  [key: string]: unknown
}

async function readJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  const text = await response.text()
  const payload = text ? (JSON.parse(text) as unknown) : null
  if (!response.ok) {
    const detail = payload && typeof payload === 'object' && 'detail' in payload
      ? String((payload as { detail: unknown }).detail)
      : `接口返回 ${response.status}`
    throw new Error(detail)
  }
  return payload as T
}

function getJson<T>(path: string): Promise<T> {
  return readJson<T>(path)
}

function postJson<T>(path: string, body: Record<string, unknown> = {}): Promise<T> {
  return readJson<T>(path, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

function queryString(params: Record<string, string | number | boolean | undefined>): string {
  const search = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== '') search.set(key, String(value))
  })
  const text = search.toString()
  return text ? `?${text}` : ''
}

export const rvApi = {
  searchLocations(filters: Record<string, string>): Promise<RvPage> {
    return getJson<RvPage>(`/api/reverification/locations${queryString(filters)}`)
  },
  seedScenario(startAcceptance = false): Promise<RvActionResult & { locations: RvRecord[]; case: RvRecord | null }> {
    return postJson(`/api/reverification/scenario/seed`, {
      reset_first: true,
      start_acceptance: startAcceptance,
    })
  },
  reset(): Promise<{ ok: boolean; message: string }> {
    return postJson('/api/reverification/reset')
  },
  listCases(filters: Record<string, string> = {}): Promise<RvPage> {
    return getJson<RvPage>(`/api/reverification/cases${queryString(filters)}`)
  },
  reviewQueue(): Promise<RvPage> {
    return getJson<RvPage>('/api/reverification/review-queue?size=100')
  },
  getCase(caseRef: string | number): Promise<RvRecord> {
    return getJson<RvRecord>(`/api/reverification/cases/${encodeURIComponent(String(caseRef))}`)
  },
  createCase(values: Record<string, unknown>): Promise<RvActionResult> {
    return postJson('/api/reverification/cases', values)
  },
  selectEvidence(caseId: number | string, evidenceId: string | number): Promise<RvActionResult> {
    return postJson(`/api/reverification/cases/${caseId}/select-evidence`, { evidence_id: evidenceId })
  },
  resumeCase(caseId: number | string, payload: Record<string, unknown> = {}): Promise<RvActionResult> {
    return postJson(`/api/reverification/cases/${caseId}/resume`, payload)
  },
  reviewCase(caseId: number | string, decision: 'approve' | 'reject', remark = ''): Promise<RvActionResult> {
    return postJson(`/api/reverification/cases/${caseId}/review`, { decision, remark })
  },
  interruptCase(caseId: number | string, reason: string): Promise<RvActionResult> {
    return postJson(`/api/reverification/cases/${caseId}/interrupt`, { reason })
  },
  recoverCase(caseId: number | string): Promise<RvActionResult> {
    return postJson(`/api/reverification/cases/${caseId}/recover`)
  },
  registerNewRound(caseId: number | string, values: Record<string, unknown>): Promise<RvActionResult> {
    return postJson(`/api/reverification/cases/${caseId}/new-round`, values)
  },
  timestampContinue(payload: Record<string, unknown>): Promise<RvActionResult> {
    return postJson('/api/timestamp/reverification-continue', payload)
  },
}
