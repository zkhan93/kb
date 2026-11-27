// Typed client for the MedVault API. Mirrors the tables in api/src/db/schema.ts.

export interface Person {
  id: number
  name: string
  /** Storage folders holding this person's records, watched recursively. */
  paths: string[]
  birthDate: string | null
  sex: string | null
  relation: string | null
  aiProvider: 'claude' | 'ollama' | 'mock' | null
  notes: string | null
}

export type DocStatus = 'queued' | 'processing' | 'ready' | 'failed'

export interface DocumentRow {
  id: number
  personId: number
  path: string
  /** No file with this content is in the watched folders any more. */
  missing: boolean
  originalName: string
  mimeType: string
  status: DocStatus
  error: string | null
  verified: boolean
  docDate: string | null
  docType: string | null
  title: string | null
  provider: string | null
  summary: string | null
  patientNameOnDoc: string | null
  aiProvider: string | null
  aiModel: string | null
  /** Read with an older AI setup; "Re-extract" refreshes it. */
  stale: boolean
  createdAt: string
}

interface Finding {
  id: number
  documentId: number
  page: number | null
}
export interface Observation extends Finding {
  name: string
  canonicalName: string
  loinc: string | null
  category: string | null
  value: number | null
  valueText: string | null
  unit: string | null
  refLow: number | null
  refHigh: number | null
  refText: string | null
  flag: 'high' | 'low' | 'normal' | 'abnormal' | null
  effectiveDate: string | null
}
export interface Medication extends Finding {
  name: string
  dose: string | null
  frequency: string | null
  route: string | null
  instructions: string | null
  startDate: string | null
  endDate: string | null
  status: string | null
  docDate?: string | null
}
export interface Condition extends Finding {
  name: string
  icd10: string | null
  onsetDate: string | null
  status: string | null
  docDate?: string | null
}
export interface Allergy extends Finding {
  substance: string
  reaction: string | null
  severity: string | null
}
export interface Immunization extends Finding {
  vaccine: string
  date: string | null
  doseNumber: string | null
}

export interface Findings {
  observations: Observation[]
  medications: Medication[]
  conditions: Condition[]
  allergies: Allergy[]
  immunizations: Immunization[]
}
export type FindingKind = keyof Findings

export interface DocumentDetail extends DocumentRow {
  findings: Findings
}

export interface LabPoint {
  id: number
  documentId: number
  value: number | null
  valueText: string | null
  unit: string | null
  refLow: number | null
  refHigh: number | null
  flag: string | null
  date: string | null
}
export interface LabSeries {
  name: string
  unit: string | null
  points: LabPoint[]
}

export interface ExtractionStatus {
  profile: string | null
  version: string | null
  counts: { current: number; stale: number; pending: number; failed: number }
}

export interface FolderListing {
  path: string
  parent: string | null
  folders: { name: string; path: string; documentCount: number }[]
  /** Documents anywhere below this folder. */
  documentCount: number
}

export interface Summary {
  person: Person
  medications: Medication[]
  conditions: Condition[]
  allergies: Allergy[]
  immunizations: Immunization[]
  labs: { name: string; unit: string | null; count: number; latest: LabPoint; previous: LabPoint | null }[]
  recentDocuments: DocumentRow[]
  documentCounts: Partial<Record<DocStatus, number>>
  unverifiedDocuments: number
}

const TOKEN_KEY = 'medvault.token'

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message)
  }
}

/** Set by the router so a 401 anywhere sends the user to the login page. */
export let onUnauthorized: () => void = () => {}
export function setUnauthorizedHandler(fn: () => void) {
  onUnauthorized = fn
}

async function request<T>(method: string, url: string, body?: unknown, raw = false): Promise<T> {
  const headers: Record<string, string> = {}
  const token = localStorage.getItem(TOKEN_KEY)
  if (token) headers.Authorization = `Bearer ${token}`
  let payload: BodyInit | undefined
  if (body instanceof FormData) payload = body
  else if (body !== undefined) {
    headers['Content-Type'] = 'application/json'
    payload = JSON.stringify(body)
  }
  const res = await fetch(url, { method, headers, body: payload })
  if (res.status === 401 && !url.endsWith('/auth/login')) {
    localStorage.removeItem(TOKEN_KEY)
    onUnauthorized()
  }
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new ApiError(err.message ?? res.statusText, res.status)
  }
  return (raw ? res.blob() : res.json()) as Promise<T>
}

const get = <T>(url: string) => request<T>('GET', url)
const post = <T>(url: string, body: unknown = {}) => request<T>('POST', url, body)
const patch = <T>(url: string, body: unknown) => request<T>('PATCH', url, body)

export const api = {
  get loggedIn() {
    return !!localStorage.getItem(TOKEN_KEY)
  },
  async login(password: string) {
    const r = await post<{ token: string }>('/api/auth/login', { password })
    localStorage.setItem(TOKEN_KEY, r.token)
  },
  logout() {
    localStorage.removeItem(TOKEN_KEY)
  },

  people: () => get<Person[]>('/api/people'),
  person: (id: number) => get<Person>(`/api/people/${id}`),
  createPerson: (p: Partial<Person>) => post<Person>('/api/people', p),
  updatePerson: (id: number, p: Partial<Person>) => patch<Person>(`/api/people/${id}`, p),
  summary: (id: number) => get<Summary>(`/api/people/${id}/summary`),
  documents: (id: number) => get<DocumentRow[]>(`/api/people/${id}/documents`),
  labs: (id: number) => get<LabSeries[]>(`/api/people/${id}/labs`),
  scan: () => post<{ queued: number }>('/api/scan'),
  /** Read-only listing of storage folders, for picking which ones to watch. */
  folders: (path = '') => get<FolderListing>(`/api/storage/folders?path=${encodeURIComponent(path)}`),

  extraction: (personId: number) => get<ExtractionStatus>(`/api/people/${personId}/extraction`),
  reextract: (personId: number) => post<{ queued: number }>(`/api/people/${personId}/reextract`),
  document: (id: number) => get<DocumentDetail>(`/api/documents/${id}`),
  updateDocument: (id: number, p: Partial<DocumentRow>) => patch<DocumentDetail>(`/api/documents/${id}`, p),
  reprocess: (id: number) => post<{ queued: number }>(`/api/documents/${id}/reprocess`),
  /** The original file, fetched with auth so it can be shown from a blob URL. */
  file: (id: number) => request<Blob>('GET', `/api/documents/${id}/file`, undefined, true),

  updateFinding: <T>(kind: FindingKind, id: number, p: Partial<T>) => patch<T>(`/api/findings/${kind}/${id}`, p),
  deleteFinding: (kind: FindingKind, id: number) => request('DELETE', `/api/findings/${kind}/${id}`),
}

export const DOC_TYPE_LABELS: Record<string, string> = {
  lab_report: 'Lab report',
  prescription: 'Prescription',
  discharge_summary: 'Discharge summary',
  consultation_note: 'Consultation',
  imaging_report: 'Imaging',
  vaccination_record: 'Vaccination',
  referral: 'Referral',
  bill_or_insurance: 'Bill / insurance',
  other: 'Other',
}

export function age(birthDate: string | null): string {
  if (!birthDate) return ''
  const b = new Date(birthDate)
  const now = new Date()
  let a = now.getFullYear() - b.getFullYear()
  if (now < new Date(now.getFullYear(), b.getMonth(), b.getDate())) a--
  return `${a} y`
}

export function fmtValue(p: { value: number | null; valueText: string | null; unit: string | null }) {
  const v = p.value ?? p.valueText ?? '—'
  return p.unit ? `${v} ${p.unit}` : String(v)
}

export const isAbnormal = (flag: string | null) => flag === 'high' || flag === 'low' || flag === 'abnormal'
