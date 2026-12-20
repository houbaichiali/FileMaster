export type Kind = 'image' | 'document' | 'spreadsheet' | 'audio' | 'video'
export type ResultKind = Kind | 'archive'

export interface FileMeta {
  id: string
  original_name: string
  format: string
  kind: Kind
  size: number
  info: { width?: number; height?: number; duration?: number; has_video?: boolean; has_audio?: boolean; pages?: number }
  targets: string[]
  previewable: boolean
  compressible?: boolean
}

export interface JobResult {
  filename: string
  original_name: string
  format: string
  mime: string
  size: number
  original_size: number
  saved_bytes: number
  saved_percent: number
  previewable: boolean
  kind: ResultKind
  compressible: boolean
  warnings: string[]
  details: Record<string, unknown>
}

export interface Job {
  id: string
  kind: string
  state: 'queued' | 'running' | 'done' | 'error'
  progress: number
  error: { code: string; params: Record<string, unknown> } | null
  result: JobResult | null
}

export interface FormatsInfo {
  conversions: Record<string, string[]>
  max_upload_mb: number | null
  ttl_minutes: number
  levels: string[]
}

export type SpreadsheetFormat = 'csv' | 'tsv' | 'xls' | 'xlsx' | 'ods'

export class ApiError extends Error {
  code: string
  params: Record<string, unknown>
  status: number
  constructor(code: string, params: Record<string, unknown> = {}, status = 0) {
    super(code)
    this.code = code
    this.params = params
    this.status = status
  }
}

const BASE = (import.meta.env.VITE_API_BASE as string | undefined) ?? '/api'

async function toError(res: Response): Promise<ApiError> {
  try {
    const body = await res.json()
    return new ApiError(body?.error?.code ?? 'internal', body?.error?.params ?? {}, res.status)
  } catch {
    return new ApiError('internal', {}, res.status)
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response
  try {
    res = await fetch(`${BASE}${path}`, init)
  } catch {
    throw new ApiError('network')
  }
  if (!res.ok) throw await toError(res)
  return res.status === 204 ? (undefined as T) : ((await res.json()) as T)
}

export function uploadFile(file: File, onProgress?: (ratio: number) => void): Promise<FileMeta> {
  if (file.size > 32 * 1024 * 1024) return uploadFileInChunks(file, onProgress)
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', `${BASE}/upload`)
    xhr.responseType = 'json'
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress?.(e.loaded / e.total)
    xhr.onerror = () => reject(new ApiError('network'))
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) return resolve(xhr.response as FileMeta)
      const body = xhr.response as { error?: { code?: string; params?: Record<string, unknown> } } | null
      reject(new ApiError(body?.error?.code ?? 'internal', body?.error?.params ?? {}, xhr.status))
    }
    const form = new FormData()
    form.append('file', file)
    xhr.send(form)
  })
}

async function uploadFileInChunks(file: File, onProgress?: (ratio: number) => void): Promise<FileMeta> {
  const chunkSize = 8 * 1024 * 1024
  const resumeKey = `fm-upload:${file.name}:${file.size}:${file.lastModified}`
  let uploadId: string | null = null
  try { uploadId = localStorage.getItem(resumeKey) } catch { /* uploads still work when browser storage is disabled */ }
  const start = async (id?: string) => {
    const response = await fetch(`${BASE}/upload-sessions`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ filename: file.name, size: file.size, ...(id ? { upload_id: id } : {}) }),
    })
    if (!response.ok) throw await toError(response)
    return response.json() as Promise<{ upload_id: string; offset: number; chunk_size: number }>
  }
  let session: { upload_id: string; offset: number; chunk_size: number }
  try {
    session = await start(uploadId ?? undefined)
  } catch (error) {
    if (!uploadId || !(error instanceof ApiError) || error.status !== 404) throw error
    uploadId = null
    session = await start()
  }
  uploadId = session.upload_id
  try { localStorage.setItem(resumeKey, uploadId) } catch { /* the session id remains available for this call */ }
  const size = Math.min(chunkSize, session.chunk_size)
  let offset = session.offset
  onProgress?.(offset / file.size)
  while (offset < file.size) {
    const end = Math.min(file.size, offset + size)
    let response: Response
    try {
      response = await fetch(`${BASE}/upload-sessions/${uploadId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/octet-stream', 'Content-Range': `bytes ${offset}-${end - 1}/${file.size}` },
        body: file.slice(offset, end),
      })
    } catch {
      throw new ApiError('network')
    }
    if (!response.ok) {
      const error = await toError(response)
      if (error.code === 'upload_session_invalid') {
        try { localStorage.removeItem(resumeKey) } catch { /* best effort */ }
      }
      throw error
    }
    const result = await response.json() as { complete: boolean; offset: number; file?: FileMeta }
    offset = result.offset ?? end
    onProgress?.(offset / file.size)
    if (result.complete && result.file) {
      try { localStorage.removeItem(resumeKey) } catch { /* best effort */ }
      return result.file
    }
  }
  throw new ApiError('upload_session_invalid')
}

export type Endpoint = 'convert' | 'compress' | 'image/edit' | 'trim' | 'organize'

export async function startJob(endpoint: Endpoint, body: Record<string, unknown>): Promise<string> {
  const data = await request<{ job_id: string }>(`/${endpoint}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  return data.job_id
}

export type OrganizeAction =
  | 'merge' | 'split' | 'extract' | 'zip'
  | 'table_merge' | 'table_sheets' | 'table_sheet_files' | 'table_split' | 'table_regions'
  | 'text_merge' | 'text_split'
  | 'image_merge'

export type ImagePageSize = 'auto' | 'a4' | 'letter'
export type ImageOrientation = 'auto' | 'portrait' | 'landscape'
export type ImageMargin = 'none' | 'small' | 'medium' | 'large'

export type TextMergeFormat = 'txt' | 'docx' | 'pdf'
export type TextSeparator = 'none' | 'blank' | 'page' | 'custom'
export type TextSplitMethod =
  | 'lines' | 'chars' | 'words' | 'paragraphs' | 'size' | 'ranges' | 'headings'
  | 'json_array' | 'jsonl' | 'xml_elements' | 'html_sections'
  | 'doc_sections' | 'doc_paragraphs' | 'doc_ranges'

export interface TextPlanFile {
  filename: string
  format: string
  supported: boolean
  notes: string[]
  elements: Record<string, number>
}

export const startOrganize = (body: {
  action: OrganizeAction
  file_ids: string[]
  pages?: number[]
  pages_per_file?: number
  output_format?: 'csv' | 'tsv' | 'xls' | 'xlsx' | 'ods'
  has_header?: boolean
  row_ranges?: [number, number][]
  merge_axis?: 'rows' | 'columns'
  blank_separator?: boolean
  allow_mismatched_headers?: boolean
  region_output?: 'sheets' | 'files'
  merge_format?: TextMergeFormat
  text_separator?: TextSeparator
  custom_text?: string
  split_method?: TextSplitMethod
  split_size?: number
  heading_level?: number
  allow_raw?: boolean
  image_page_size?: ImagePageSize
  image_orientation?: ImageOrientation
  image_margin?: ImageMargin
  image_quality?: number
}) =>
  startJob('organize', body)

export const inspectOrganize = (body: { file_ids: string[]; output_format: SpreadsheetFormat; has_header: boolean }) =>
  request<{ header_mismatch: boolean; tables: { filename: string; sheets: number; columns: string[] }[] }>('/organize/inspect', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })

export const inspectTextMerge = (body: { file_ids: string[]; output_format: TextMergeFormat }) =>
  request<{ output_format: TextMergeFormat; files: TextPlanFile[] }>('/organize/inspect-text', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })

export const getJob = (id: string) => request<Job>(`/jobs/${id}`)
export const getFormats = () => request<FormatsInfo>('/formats')
export const getHealth = () => request<{ status: string; ffmpeg: boolean; ffprobe: boolean }>('/health')
export const getFile = (id: string) => request<FileMeta>(`/files/${id}`)
export const adoptJob = (jobId: string) => request<FileMeta>(`/jobs/${jobId}/adopt`, { method: 'POST' })
export const deleteFile = (id: string) => request<void>(`/files/${id}`, { method: 'DELETE' })

export const sourcePreviewUrl = (fileId: string) => `${BASE}/files/${fileId}/preview`
export const jobPreviewUrl = (jobId: string) => `${BASE}/jobs/${jobId}/preview`
export const jobDownloadUrl = (jobId: string) => `${BASE}/jobs/${jobId}/download`

export async function isJobAvailable(jobId: string): Promise<boolean> {
  try {
    const job = await getJob(jobId)
    return job.state === 'done' && job.result !== null
  } catch {
    return false
  }
}

export async function pollJob(id: string, onUpdate: (job: Job) => void, signal?: AbortSignal): Promise<Job> {
  for (;;) {
    if (signal?.aborted) throw new DOMException('aborted', 'AbortError')
    const job = await getJob(id)
    onUpdate(job)
    if (job.state === 'done' || job.state === 'error') return job
    await new Promise((r) => setTimeout(r, 500))
  }
}
