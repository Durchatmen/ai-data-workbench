export interface ApiError { code: string; message: string }
export interface Attempt {
  attempt_id: string
  task_key: string
  state: string
  stage: string | null
  action: string
  model_mode: string | null
  queued_at: string
  started_at: string | null
  finished_at: string | null
  error: ApiError | null
  result_id?: string | null
}
export interface Asset { asset_id: string; asset_name: string; asset_type: string; brand_id: string }
export interface Metrics { expected_tasks: number; valid_completed: number; mention_rate: number | null; completion_rate: number | null }
export interface Overview extends Metrics {
  anomalous_tasks: number
  comparison: (Metrics & { platform: string })[]
  options: { assets: Asset[]; platforms: string[]; dates: string[] }
}
export interface Task {
  task_key: string
  asset_name: string
  brand_name: string
  platform: string
  business_date: string
  question: string
  analysis_due_at: string
}
export interface TaskRow extends Task {
  latest_attempt: Attempt | null
  attempt_count: number
  has_valid_result: boolean
}
export interface Capture { capture_id: string; raw_answer: string; source_url: string | null }
export interface Analysis {
  result_id: string
  model_mode: string
  model_name: string
  result_version: number
  output: {
    summary: string; brand_mentioned: boolean; recommended: boolean
    evidence_text: string; citation_urls: string[]; risk_flags: string[]
  }
}
export interface TaskDetail {
  task: Task; latest_attempt: Attempt | null; attempts: Attempt[]
  // capture 供重新解析使用，result_capture 是当前结论的取证来源。
  capture: Capture | null; result_capture: Capture | null; current_result: Analysis | null
}
export interface Resolution { status: string; attempt_id?: string | null; result_id?: string }
export interface Finding {
  finding_id: string; task_key: string | null; category: string; message: string
  due_at: string | null; evidence: Record<string, unknown>; resolution: Resolution
}
// evidence 属于巡检基准时点，resolution 是查询时重新计算的处理状态。
export interface Audit {
  audit_id: string; as_of: string; summary: Record<string, number>; findings: Finding[]
}
export interface Submission extends Resolution { task_key: string; state?: string }

export async function api<T>(path: string, body?: object): Promise<T> {
  const response = await fetch(`/api/v1${path}`, body === undefined ? undefined : {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
  })
  const data = await response.json()
  // 这里只抛出 HTTP 请求错误，任务执行失败仍从尝试响应读取。
  if (!response.ok) throw new Error(data.error?.message ?? `请求失败（HTTP ${response.status}）`)
  return data as T
}
