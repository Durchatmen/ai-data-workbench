<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { api, type Attempt, type Audit, type Finding, type Overview, type Submission, type TaskDetail, type TaskRow } from './api'

const initial = new URLSearchParams(location.search)
// 筛选和当前详情保存在 URL 中，刷新后仍从后端查询对应记录。
const filters = reactive({
  brand_id: initial.get('brand_id') ?? '',
  asset_id: initial.get('asset_id') ?? '',
  platform: initial.get('platform') ?? '',
  date_from: initial.get('date_from') ?? '',
  date_to: initial.get('date_to') ?? '',
})
const page = ref(initial.get('audit') ? 'audit' : 'overview')
const auditId = ref(initial.get('audit') ?? '')
const taskKey = ref(initial.get('task') ?? '')
const selectedAttempt = ref(initial.get('attempt') ?? '')
const overview = ref<Overview>()
const tasks = ref<TaskRow[]>([])
const detail = ref<TaskDetail>()
const audit = ref<Audit>()
const attempt = ref<Attempt>()
const findingEvidence = ref<Finding>()
const attemptOpen = ref(Boolean(selectedAttempt.value))
const busy = ref('')
const error = ref('')
const notice = ref('')
const modelMode = ref('mock')
const auditTime = ref('2026-10-12T09:00')
const category = ref('')
const taskSearch = ref('')
const evidenceOpen = ref(false)
let refreshVersion = 0
let detailVersion = 0
let polling: ReturnType<typeof setTimeout> | undefined

const stateLabels: Record<string, string> = {
  queued: '排队中', running: '执行中', completed: '已完成', failed: '执行失败',
  collection_failed: '采集失败', analysis_failed: '分析失败',
}
const categoryLabels: Record<string, string> = {
  missing_task: '任务缺失', collection_failed: '采集失败', analysis_failed: '分析失败',
  queued_stale: '排队超时', running_stale: '执行卡住', duplicate_attempt: '重复执行',
  completed_without_result: '完成无结果', invalid_evidence: '证据不符',
  unsupported_citation: '引用不符', delivery_risk: '交付风险', delivery_late: '交付逾期',
  aggregate_inconsistency: '快照差异',
}
const resolutionLabels: Record<string, string> = {
  already_resolved: '已恢复', in_progress: '处理中', recoverable: '可恢复',
  review_only: '查看证据', input_unavailable: '缺少恢复输入',
}
const productOptions = computed(() => overview.value?.options.assets.filter(
  item => item.asset_type === 'product' && (!filters.brand_id || item.brand_id === filters.brand_id),
) ?? [])
const taskRows = computed(() => {
  const term = taskSearch.value.trim().toLowerCase()
  return tasks.value.filter(row => !term || [row.task_key, row.asset_name, row.question].some(
    text => text.toLowerCase().includes(term),
  ))
})
const findings = computed(() => audit.value?.findings.filter(
  item => !category.value || item.category === category.value,
) ?? [])
const cards = computed(() => [
  { title: '应有任务', number: overview.value?.expected_tasks ?? 0, theme: 'neutral' },
  { title: '有效完成', number: overview.value?.valid_completed ?? 0, theme: 'green' },
  { title: '异常任务', number: overview.value?.anomalous_tasks ?? 0, theme: 'amber' },
  { title: '完成率', number: percent(overview.value?.completion_rate), theme: 'teal' },
  { title: '提及率', number: percent(overview.value?.mention_rate), theme: 'blue' },
])
const dateFormat = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
})

function percent(value?: number | null) {
  return value == null ? '—' : `${(value * 100).toFixed(1)}%`
}
function displayTime(value?: string | null) {
  return value ? dateFormat.format(new Date(value)) : '—'
}
function safeUrl(value: string) {
  // 证据文本可原样展示，浏览器仅为 HTTP(S) 来源生成链接。
  try {
    const url = new URL(value)
    return ['https:', 'http:'].includes(url.protocol) ? url.href : undefined
  } catch {
    return undefined
  }
}
function pathFor(key: string) {
  return `/tasks/${encodeURIComponent(key)}`
}
function appliedFilters() {
  return Object.fromEntries(Object.entries(filters).filter(([, value]) => value))
}
function syncUrl() {
  const query = new URLSearchParams(appliedFilters())
  if (page.value === 'audit' && auditId.value) query.set('audit', auditId.value)
  if (taskKey.value) query.set('task', taskKey.value)
  if (attemptOpen.value && selectedAttempt.value) query.set('attempt', selectedAttempt.value)
  history.replaceState(null, '', query.size ? `?${query}` : location.pathname)
}
function showError(problem: unknown) {
  error.value = problem instanceof Error ? problem.message : String(problem)
}
async function refresh() {
  // 快速切换筛选时，旧请求可能后返回。只有最近一轮请求可更新总览和列表。
  const version = ++refreshVersion
  const query = new URLSearchParams(appliedFilters())
  try {
    const [summary, list] = await Promise.all([
      api<Overview>(`/overview?${query}`), api<{ items: TaskRow[] }>(`/tasks?${query}`),
    ])
    if (version === refreshVersion) {
      overview.value = summary
      tasks.value = list.items
    }
  } catch (problem) {
    if (version === refreshVersion) showError(problem)
  }
}
async function refreshDetail() {
  // 任务详情请求独立编号，防止旧任务的原文覆盖刚切换的任务。
  const version = ++detailVersion
  const key = taskKey.value
  if (!key) return
  const next = await api<TaskDetail>(pathFor(key))
  if (version === detailVersion && key === taskKey.value) detail.value = next
}
async function refreshAudit() {
  const id = auditId.value
  if (!id) return
  const next = await api<Audit>(`/audits/${id}`)
  if (id === auditId.value) audit.value = next
}
async function openTask(key: string) {
  if (taskKey.value !== key) detail.value = undefined
  taskKey.value = key
  try { await refreshDetail() } catch (problem) { showError(problem) }
}
function clearFilters() {
  Object.assign(filters, { brand_id: '', asset_id: '', platform: '', date_from: '', date_to: '' })
}
function chooseBrand() {
  if (!productOptions.value.some(item => item.asset_id === filters.asset_id)) filters.asset_id = ''
}
async function action(label: string, run: () => Promise<void>) {
  if (busy.value) return
  busy.value = label
  error.value = ''
  notice.value = ''
  try { await run() } catch (problem) { showError(problem) } finally { busy.value = '' }
}
function loadSeed() {
  return action('seed', async () => {
    const result = await api<{ counts: Record<string, { inserted: number; existing: number }> }>('/seed/load', {})
    const count = result.counts.expected_tasks
    notice.value = `数据加载完成 · 新增 ${count.inserted} 条任务，已存在 ${count.existing} 条。`
    await refresh()
  })
}
function startAudit() {
  return action('audit', async () => {
    if (!auditTime.value) throw new Error('请选择巡检基准时间。')
    // datetime-local 不携带时区，界面明确约定此输入是北京时间。
    const asOf = auditTime.value.length === 16 ? `${auditTime.value}:00+08:00` : `${auditTime.value}+08:00`
    const result = await api<{ audit_id: string }>('/audits', { ...appliedFilters(), as_of: asOf })
    auditId.value = result.audit_id
    category.value = ''
    page.value = 'audit'
    await refreshAudit()
  })
}
function openAttempt(id: string) {
  if (polling) clearTimeout(polling)
  selectedAttempt.value = id
  attempt.value = undefined
  attemptOpen.value = true
  void pollAttempt(id)
}
async function pollAttempt(id: string) {
  try {
    const next = await api<Attempt>(`/attempts/${id}`)
    if (id !== selectedAttempt.value) return
    const previous = attempt.value?.state
    attempt.value = next
    // 活动状态继续轮询，进入终态后重读总览、详情和巡检处理状态。
    if (['queued', 'running'].includes(next.state)) {
      polling = setTimeout(() => void pollAttempt(id), 400)
    } else if (previous !== next.state) {
      await Promise.all([refresh(), refreshDetail(), refreshAudit()])
    }
  } catch (problem) {
    if (id === selectedAttempt.value) showError(problem)
  }
}
function reanalyze(key: string) {
  return action('parse', async () => {
    const result = await api<Submission>(`${pathFor(key)}/reanalyze`, {})
    if (result.attempt_id) openAttempt(result.attempt_id)
  })
}
function recover(finding: Finding) {
  if (!finding.task_key) return
  const key = finding.task_key
  return action('recover', async () => {
    // 以提交时后端的判定为准，打开成功记录或复用的活动尝试。
    const accepted = await api<Submission>(`${pathFor(key)}/recover`, { finding_id: finding.finding_id })
    if (accepted.status === 'already_resolved') notice.value = '该发现已恢复。'
    if (accepted.attempt_id) openAttempt(accepted.attempt_id)
    await refreshAudit()
  })
}
function showEvidence(finding: Finding) {
  findingEvidence.value = finding
  evidenceOpen.value = true
}
watch(filters, () => { syncUrl(); void refresh() })
watch([taskKey, page, auditId, attemptOpen, selectedAttempt], syncUrl)
onMounted(async () => {
  try {
    const health = await api<{ model_mode: string }>('/health')
    modelMode.value = health.model_mode
    await Promise.all([refresh(), refreshDetail(), refreshAudit()])
    if (selectedAttempt.value) openAttempt(selectedAttempt.value)
  } catch (problem) { showError(problem) }
})
onBeforeUnmount(() => { if (polling) clearTimeout(polling) })
</script>

<template>
  <div class="shell">
    <header class="topbar">
      <div class="top-inner">
        <a class="identity" href="/" aria-label="工作台首页">
          <svg class="identity-mark" viewBox="0 0 40 40" aria-hidden="true">
            <rect width="40" height="40" rx="12" fill="currentColor"/>
            <path d="M9 22h5l3-8 5 13 3-7h6" fill="none" stroke="#fff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>
          </svg>
          <span>AI 监测工作台</span>
        </a>
        <nav aria-label="主导航">
          <button :class="{ active: page === 'overview' }" @click="page = 'overview'">监测总览</button>
          <button :class="{ active: page === 'audit' }" @click="page = 'audit'">巡检记录</button>
        </nav>
        <span class="mode"><i></i>{{ modelMode.toUpperCase() }} 模式</span>
      </div>
    </header>

    <main class="main">
      <div class="page-heading">
        <div>
          <h1>{{ page === 'overview' ? '监测总览' : '任务巡检' }}</h1>
          <p>{{ page === 'overview' ? '查看品牌与产品在各 AI 平台回答中的表现。' : '按业务时点检查交付风险，并处理仍可恢复的任务。' }}</p>
        </div>
        <el-button type="primary" size="large" :loading="busy === 'seed'" @click="loadSeed">加载测试数据</el-button>
      </div>

      <el-alert v-if="error" :title="error" type="error" show-icon @close="error = ''" />
      <el-alert v-if="notice" :title="notice" type="success" show-icon @close="notice = ''" />

      <section class="panel filter-panel" aria-label="筛选">
        <label>品牌<select v-model="filters.brand_id" aria-label="品牌" @change="chooseBrand">
          <option value="">全部品牌</option>
          <option v-for="item in overview?.options.assets.filter(asset => asset.asset_type === 'brand')" :key="item.asset_id" :value="item.asset_id">{{ item.asset_name }}</option>
        </select></label>
        <label>产品<select v-model="filters.asset_id" aria-label="产品">
          <option value="">全部产品</option>
          <option v-for="item in productOptions" :key="item.asset_id" :value="item.asset_id">{{ item.asset_name }}</option>
        </select></label>
        <label>AI 平台<select v-model="filters.platform" aria-label="AI 平台">
          <option value="">全部平台</option>
          <option v-for="platform in overview?.options.platforms" :key="platform">{{ platform }}</option>
        </select></label>
        <label>起始业务日<input v-model="filters.date_from" type="date" aria-label="起始业务日"></label>
        <label>结束业务日<input v-model="filters.date_to" type="date" aria-label="结束业务日"></label>
        <el-button text @click="clearFilters">清除筛选</el-button>
      </section>

      <template v-if="page === 'overview'">
        <section class="metrics" aria-label="监测指标">
          <article v-for="item in cards" :key="item.title" class="metric panel" :class="item.theme">
            <span>{{ item.title }}</span>
            <strong>{{ item.number }}</strong>
          </article>
        </section>

        <div class="overview-grid">
          <section class="panel comparison">
            <div class="section-heading"><h2>平台提及率</h2><span>按有效结果计算</span></div>
            <div v-if="!overview?.comparison.length" class="empty-note">暂无平台数据</div>
            <div v-for="item in overview?.comparison" :key="item.platform" class="comparison-row">
              <div><strong>{{ item.platform }}</strong><span>{{ percent(item.mention_rate) }}</span></div>
              <div class="bar-track"><span :style="{ width: percent(item.mention_rate ?? 0) }"></span></div>
              <small>{{ item.valid_completed }} / {{ item.expected_tasks }} 条有效完成</small>
            </div>
          </section>
          <section class="panel audit-entry">
            <div class="section-heading"><h2>交付巡检</h2></div>
            <label>巡检基准（北京时间）<input v-model="auditTime" type="datetime-local"></label>
            <div class="audit-actions">
              <el-button type="primary" :loading="busy === 'audit'" @click="startAudit">运行巡检</el-button>
              <button class="text-action" @click="page = 'audit'">查看巡检结果 →</button>
            </div>
          </section>
        </div>

        <section class="panel table-panel">
          <div class="section-heading table-heading">
            <div><h2>监测任务</h2><span>{{ taskRows.length }} 条任务</span></div>
            <el-input v-model="taskSearch" clearable placeholder="搜索任务键、资产或提问" aria-label="搜索任务" />
          </div>
          <el-table :data="taskRows" empty-text="暂无任务，请加载测试数据或调整筛选" height="428">
            <el-table-column min-width="250" label="任务 / 提问">
              <template #default="{ row }">
                <button class="task-link" @click="openTask(row.task_key)">{{ row.asset_name }}</button>
                <div class="mono">{{ row.task_key }}</div>
                <div class="muted">{{ row.question }}</div>
              </template>
            </el-table-column>
            <el-table-column prop="platform" label="平台" min-width="108" />
            <el-table-column label="最近执行" min-width="150">
              <template #default="{ row }">
                <span class="pill" :data-state="row.latest_attempt?.state">{{ stateLabels[row.latest_attempt?.state] ?? '未执行' }}</span>
                <div v-if="row.latest_attempt?.error" class="mono error-code">{{ row.latest_attempt.error.code }}</div>
              </template>
            </el-table-column>
            <el-table-column prop="attempt_count" label="尝试次数" width="90" />
            <el-table-column label="有效结果" width="100">
              <template #default="{ row }"><span :class="row.has_valid_result ? 'valid-text' : 'muted'">{{ row.has_valid_result ? '已生效' : '待完成' }}</span></template>
            </el-table-column>
            <el-table-column label="操作" width="88">
              <template #default="{ row }"><el-button text type="primary" @click="openTask(row.task_key)">详情</el-button></template>
            </el-table-column>
          </el-table>
        </section>
      </template>

      <template v-else>
        <section class="panel audit-controls">
          <label>巡检基准（北京时间）<input v-model="auditTime" type="datetime-local"></label>
          <el-button type="primary" :loading="busy === 'audit'" @click="startAudit">运行巡检</el-button>
          <span v-if="audit" class="muted">结果基准 {{ displayTime(audit.as_of) }}</span>
        </section>
        <section v-if="audit" class="panel table-panel">
          <div class="section-heading table-heading">
            <div><h2>巡检发现</h2><span>{{ findings.length }} 条记录</span></div>
            <select v-model="category" aria-label="异常类型">
              <option value="">全部异常</option>
              <option v-for="(count, kind) in audit.summary" :key="kind" :value="kind">{{ categoryLabels[kind] ?? kind }} · {{ count }}</option>
            </select>
          </div>
          <el-table :data="findings" height="526" empty-text="此巡检没有匹配的发现">
            <el-table-column label="异常与对象" min-width="255">
              <template #default="{ row }">
                <strong>{{ categoryLabels[row.category] ?? row.category }}</strong>
                <div v-if="row.task_key"><button class="text-action mono" @click="openTask(row.task_key)">{{ row.task_key }}</button></div>
                <div v-else class="mono">{{ row.evidence.brand_id }} / {{ row.evidence.platform }} / {{ row.evidence.business_date }}</div>
              </template>
            </el-table-column>
            <el-table-column label="判定与截止" min-width="220">
              <template #default="{ row }"><div>{{ row.message }}</div><div class="muted">{{ displayTime(row.due_at) }}</div></template>
            </el-table-column>
            <el-table-column label="当前处理" min-width="128">
              <template #default="{ row }"><span class="pill" :data-state="row.resolution.status">{{ resolutionLabels[row.resolution.status] ?? row.resolution.status }}</span></template>
            </el-table-column>
            <el-table-column label="操作" min-width="188">
              <template #default="{ row }">
                <el-button text size="small" @click="showEvidence(row)">证据</el-button>
                <el-button v-if="row.resolution.status === 'recoverable'" text type="primary" size="small" @click="recover(row)">恢复</el-button>
                <el-button v-else-if="row.resolution.attempt_id" text type="primary" size="small" @click="openAttempt(row.resolution.attempt_id)">查看尝试</el-button>
                <el-button v-else-if="row.resolution.status === 'already_resolved' && row.task_key" text type="primary" size="small" @click="openTask(row.task_key)">查看结果</el-button>
              </template>
            </el-table-column>
          </el-table>
        </section>
        <section v-else class="panel empty-note audit-empty">选择巡检时点后运行巡检。</section>
      </template>
    </main>

    <el-drawer :model-value="Boolean(taskKey)" title="任务详情" size="min(700px, 96vw)" @close="taskKey = ''; detail = undefined">
      <template v-if="detail">
        <div class="detail-head">
          <div><h2>{{ detail.task.asset_name }}</h2><p class="mono">{{ detail.task.task_key }}</p></div>
          <el-button type="primary" :disabled="!detail.capture" :loading="busy === 'parse'" @click="reanalyze(detail.task.task_key)">重新解析</el-button>
        </div>
        <el-alert v-if="error" :title="error" type="error" show-icon @close="error = ''" />
        <p>{{ detail.task.question }}</p>
        <div class="detail-status">
          <span>最近执行 <strong>{{ stateLabels[detail.latest_attempt?.state ?? ''] ?? '未执行' }}</strong></span>
          <span>有效结果 <strong>{{ detail.current_result ? '已生效' : '暂无' }}</strong></span>
          <span>截止 <strong>{{ displayTime(detail.task.analysis_due_at) }}</strong></span>
        </div>
        <section class="detail-section">
          <h3>结构化结论 <span v-if="detail.current_result" class="pill">{{ detail.current_result.model_mode.toUpperCase() }} · v{{ detail.current_result.result_version }}</span></h3>
          <template v-if="detail.current_result">
            <p>{{ detail.current_result.output.summary }}</p>
            <p>提及 {{ detail.current_result.output.brand_mentioned ? '是' : '否' }} · 推荐 {{ detail.current_result.output.recommended ? '是' : '否' }} · 风险 {{ detail.current_result.output.risk_flags.join('、') || '无' }}</p>
            <blockquote>{{ detail.current_result.output.evidence_text }}</blockquote>
            <div v-for="url in detail.current_result.output.citation_urls" :key="url" class="reference">
              <a v-if="safeUrl(url)" :href="safeUrl(url)" rel="noopener noreferrer" target="_blank">{{ url }}</a><span v-else>{{ url }}</span>
            </div>
            <small class="muted">结果来源 {{ detail.current_result.model_name }} · {{ detail.current_result.result_id }}</small>
          </template>
          <p v-else class="muted">暂无通过校验的分析结果。</p>
        </section>
        <section class="detail-section">
          <h3>{{ detail.result_capture ? '结果对应原始回答' : '原始回答' }}</h3>
          <pre v-if="detail.result_capture ?? detail.capture">{{ (detail.result_capture ?? detail.capture)?.raw_answer }}</pre>
          <p v-else class="muted">暂无可用采集原文。</p>
          <details v-if="detail.capture && detail.result_capture && detail.capture.capture_id !== detail.result_capture.capture_id">
            <summary>查看最新采集原文</summary><pre>{{ detail.capture.raw_answer }}</pre>
          </details>
        </section>
        <section class="detail-section">
          <h3>执行历史</h3>
          <div v-if="!detail.attempts.length" class="muted">尚无执行尝试。</div>
          <div v-for="item in detail.attempts" :key="item.attempt_id" class="history-row">
            <span class="pill" :data-state="item.state">{{ stateLabels[item.state] ?? item.state }}</span>
            <button class="text-action mono" @click="openAttempt(item.attempt_id)">{{ item.attempt_id }}</button>
            <span v-if="item.error" class="error-code mono">{{ item.error.code }}</span>
          </div>
        </section>
      </template>
      <p v-else class="muted">正在读取任务详情…</p>
    </el-drawer>

    <el-dialog v-model="attemptOpen" title="执行尝试" width="min(560px, 94vw)" append-to-body>
      <template v-if="attempt">
        <div class="attempt-header">
          <span class="pill" :data-state="attempt.state">{{ stateLabels[attempt.state] ?? attempt.state }}</span>
          <span class="mode">{{ attempt.model_mode?.toUpperCase() ?? '—' }}</span>
        </div>
        <p class="mono">{{ attempt.attempt_id }}</p>
        <p>阶段 {{ attempt.stage ?? '—' }} · 提交 {{ displayTime(attempt.queued_at) }}</p>
        <p v-if="attempt.started_at">开始 {{ displayTime(attempt.started_at) }} · 结束 {{ displayTime(attempt.finished_at) }}</p>
        <el-alert v-if="attempt.error" :title="attempt.error.message" :description="attempt.error.code" type="error" :closable="false" />
        <p v-if="attempt.state === 'completed'" class="valid-text">结果已通过校验并保存。</p>
        <el-button v-if="attempt.state === 'failed' && detail?.capture && detail.task.task_key === attempt.task_key" type="primary" @click="reanalyze(attempt.task_key)">重新解析</el-button>
      </template>
      <p v-else class="muted">正在读取执行尝试…</p>
    </el-dialog>

    <el-dialog v-model="evidenceOpen" title="巡检证据" width="min(640px, 94vw)">
      <template v-if="findingEvidence">
        <h3>{{ categoryLabels[findingEvidence.category] ?? findingEvidence.category }}</h3>
        <p>{{ findingEvidence.message }}</p>
        <template v-if="findingEvidence.category === 'aggregate_inconsistency'">
          <p>快照生成时间 {{ displayTime(String(findingEvidence.evidence.generated_at)) }}</p>
          <div class="evidence-values">
            <div><strong>原报表</strong><pre>{{ JSON.stringify(findingEvidence.evidence.reported, null, 2) }}</pre></div>
            <div><strong>明细重算</strong><pre>{{ JSON.stringify(findingEvidence.evidence.computed, null, 2) }}</pre></div>
          </div>
        </template>
        <pre v-else>{{ JSON.stringify(findingEvidence.evidence, null, 2) }}</pre>
      </template>
    </el-dialog>
  </div>
</template>
