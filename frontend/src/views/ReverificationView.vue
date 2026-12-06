<template>
  <section class="rv-page" data-testid="reverification-page" data-module="reverification">
    <header class="page-head">
      <div>
        <h2>补验签章定位</h2>
        <p class="page-desc">
          按证书、签章时间区间和验签结论定位原签章；补验受理、独立资格、凭据选择、时间戳续办和待复核来源全程留痕。
          旧时间凭据与更正后证明分别关联各自依据，详情只显示实际采用的一个来源，不混拼。
        </p>
      </div>
      <div class="page-actions">
        <button
          class="btn primary"
          data-testid="rv-seed-scenario"
          type="button"
          :disabled="actionLoading === 'seed'"
          @click="seedScenario"
        >
          {{ actionLoading === 'seed' ? '载入中…' : '载入 R20/R21 场景' }}
        </button>
        <button class="btn" data-testid="rv-refresh" type="button" @click="refreshAll">刷新</button>
      </div>
    </header>

    <div class="stat-row">
      <article class="stat-card">
        <span class="stat-label">定位结果</span>
        <strong class="stat-value">{{ locationTotal }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">待复核清单</span>
        <strong class="stat-value">{{ queueTotal }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">补验案件</span>
        <strong class="stat-value">{{ cases.length }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">已生效补验</span>
        <strong class="stat-value">{{ effectiveCount }}</strong>
      </article>
    </div>

    <nav class="rv-tabs" aria-label="补验视图切换">
      <button
        class="rv-tab"
        :class="{ active: tab === 'search' }"
        data-testid="rv-tab-search"
        type="button"
        @click="tab = 'search'"
      >
        签章定位检索
      </button>
      <button
        class="rv-tab"
        :class="{ active: tab === 'queue' }"
        data-testid="rv-tab-queue"
        type="button"
        @click="switchTab('queue')"
      >
        待复核清单 <span class="rv-badge">{{ queueTotal }}</span>
      </button>
      <button
        class="rv-tab"
        :class="{ active: tab === 'cases' }"
        data-testid="rv-tab-cases"
        type="button"
        @click="switchTab('cases')"
      >
        补验案件
      </button>
    </nav>

    <p v-if="errorMessage" class="rv-message error" role="alert" data-testid="rv-error">
      {{ errorMessage }}
    </p>
    <p v-else-if="notice" class="rv-message success" role="status">{{ notice }}</p>

    <div v-if="tab === 'search'">
      <form class="filter-bar rv-filter" data-testid="rv-search-form" @submit.prevent="runSearch">
        <label class="filter-item">
          <span>证书编号</span>
          <input
            v-model="filters.certificate_no"
            data-testid="rv-filter-certificate"
            placeholder="如 CERT-REV-SAME"
          />
        </label>
        <label class="filter-item">
          <span>签章开始时间</span>
          <input v-model="filters.start_time" data-testid="rv-filter-start" type="datetime-local" />
        </label>
        <label class="filter-item">
          <span>签章结束时间</span>
          <input v-model="filters.end_time" data-testid="rv-filter-end" type="datetime-local" />
        </label>
        <label class="filter-item">
          <span>验签结论</span>
          <select v-model="filters.verify_conclusion" data-testid="rv-filter-conclusion">
            <option value="">全部结论</option>
            <option value="验签通过">验签通过</option>
            <option value="验签失败">验签失败</option>
            <option value="待核验">待核验</option>
          </select>
        </label>
        <label class="filter-item">
          <span>结果编号</span>
          <input
            v-model="filters.result_no"
            data-testid="rv-filter-result"
            placeholder="如 R20，可按编号恢复"
          />
        </label>
        <label class="filter-item">
          <span>时间口径</span>
          <select v-model="filters.time_field" data-testid="rv-filter-time-field">
            <option value="any">保留时间任一</option>
            <option value="current">当前/更正后</option>
            <option value="original">更正前原时间</option>
          </select>
        </label>
        <button class="btn primary" data-testid="rv-query" type="submit" :disabled="loading">
          {{ loading ? '检索中…' : '定位检索' }}
        </button>
        <button class="btn ghost" data-testid="rv-reset" type="button" @click="resetFilters">
          重置条件
        </button>
      </form>

      <div class="table-scroll">
        <table class="data-table rv-table">
          <thead>
            <tr>
              <th>结果编号</th>
              <th>证书编号</th>
              <th>签章时间</th>
              <th>验签结论</th>
              <th>来源</th>
              <th>轮次</th>
              <th>补验查找凭证</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in locations"
              :key="row.id ?? row.result_no"
              :data-testid="`rv-location-row-${row.result_no}`"
              :data-result-no="row.result_no"
            >
              <td class="rv-strong">{{ row.result_no }}</td>
              <td>{{ row.certificate_no }}</td>
              <td>
                <div>{{ row.signed_at }}</div>
                <div v-if="row.time_corrected" class="rv-sub">
                  原时间：{{ row.original_signed_at }}
                </div>
              </td>
              <td>
                <span class="rv-pill" :class="conclusionClass(row.verify_conclusion)">
                  {{ row.verify_conclusion }}
                </span>
              </td>
              <td>
                <span class="rv-pill" :class="row.source_confirmed ? 'ok' : 'warn'">
                  {{ row.source_confirmed ? '已确认' : '未确认' }}
                </span>
              </td>
              <td>{{ row.round_id }}</td>
              <td><code>{{ row.lookup_credential }}</code></td>
              <td class="row-actions">
                <button
                  class="link"
                  :data-testid="`rv-detail-${row.result_no}`"
                  type="button"
                  @click="openLocation(row)"
                >
                  详情/补验
                </button>
                <button
                  class="link"
                  :data-testid="`rv-accept-${row.result_no}`"
                  type="button"
                  :disabled="actionLoading === `accept-${row.result_no}`"
                  @click="acceptLocation(row)"
                >
                  提交受理
                </button>
              </td>
            </tr>
            <tr v-if="!locations.length">
              <td colspan="8" class="empty-state">
                暂无定位结果。可调整条件，或点击右上角“载入 R20/R21 场景”查看同证书同分钟两条独立签章。
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <footer class="page-foot">
        <span>共 {{ locationTotal }} 条签章定位；同证书同分钟的 R20/R21 分别保留结果编号</span>
      </footer>
    </div>

    <div v-else-if="tab === 'queue'" class="table-scroll">
      <table class="data-table rv-table">
        <thead>
          <tr>
            <th>复核编号</th>
            <th>案件编号</th>
            <th>结果编号</th>
            <th>证书</th>
            <th>实际采用依据</th>
            <th>采用时间</th>
            <th>状态</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in queue" :key="item.id" :data-testid="`rv-queue-row-${item.id}`">
            <td>{{ item.review_no || '—' }}</td>
            <td>{{ item.case_no }}</td>
            <td class="rv-strong">{{ item.result_no }}</td>
            <td>{{ item.certificate_no }}</td>
            <td>{{ item.adoption?.basis_label || '—' }}</td>
            <td>{{ item.adopted_time || '—' }}</td>
            <td><span class="rv-pill info">{{ item.status }}</span></td>
            <td>
              <button class="link" type="button" :data-testid="`rv-open-queue-${item.id}`" @click="openCase(item.id)">
                打开详情
              </button>
            </td>
          </tr>
          <tr v-if="!queue.length">
            <td colspan="8" class="empty-state">待复核清单为空；时间戳续办成功的补验结果会落到这里。</td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-else class="table-scroll">
      <table class="data-table rv-table">
        <thead>
          <tr>
            <th>案件编号</th>
            <th>受理编号</th>
            <th>结果编号</th>
            <th>证书</th>
            <th>状态</th>
            <th>采用时间</th>
            <th>采用凭据</th>
            <th>受理人</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in cases" :key="item.id" :data-testid="`rv-case-row-${item.id}`">
            <td>{{ item.case_no }}</td>
            <td>{{ item.acceptance_no }}</td>
            <td class="rv-strong">{{ item.result_no }}</td>
            <td>{{ item.certificate_no }}</td>
            <td><span class="rv-pill" :class="caseStatusClass(item.status)">{{ item.status }}</span></td>
            <td>{{ item.adopted_time || '未选定' }}</td>
            <td>{{ item.adoption?.evidence_no || '—' }}</td>
            <td>{{ item.accepted_by }}</td>
            <td>
              <button class="link" type="button" :data-testid="`rv-open-case-${item.id}`" @click="openCase(item.id)">
                打开详情
              </button>
            </td>
          </tr>
          <tr v-if="!cases.length">
            <td colspan="9" class="empty-state">暂无补验受理案件。</td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-if="detail" class="modal-backdrop" data-testid="rv-detail-modal" @click.self="closeDetail">
      <div class="modal rv-modal" role="dialog" aria-modal="true" aria-label="补验案件详情">
        <div class="rv-modal-head">
          <div>
            <h3>{{ detail.result_no }} 补验详情</h3>
            <p class="rv-sub">{{ detail.case_no || '定位记录预览' }} · {{ detail.status }}</p>
          </div>
          <button class="btn ghost" data-testid="rv-close-detail" type="button" @click="closeDetail">关闭</button>
        </div>

        <div v-if="detailLoading" class="rv-loading">正在读取案件关联来源…</div>
        <template v-else>
          <div class="rv-detail-grid">
            <section class="rv-card">
              <h4>原签章定位</h4>
              <dl class="rv-dl">
                <dt>结果编号</dt><dd>{{ detail.location?.result_no || detail.result_no }}</dd>
                <dt>证书编号</dt><dd>{{ detail.location?.certificate_no || detail.certificate_no }}</dd>
                <dt>当前签章时间</dt><dd>{{ detail.location?.signed_at || '—' }}</dd>
                <dt>更正前时间</dt><dd>{{ detail.location?.original_signed_at || '未更正' }}</dd>
                <dt>验签结论</dt><dd>{{ detail.location?.verify_conclusion || '—' }}</dd>
                <dt>查找凭证</dt><dd><code>{{ detail.location?.lookup_credential || '—' }}</code></dd>
                <dt>独立轮次</dt><dd>{{ detail.location?.round_id || detail.round_id || '—' }}</dd>
              </dl>
            </section>

            <section class="rv-card">
              <h4>独立资格与办理范围</h4>
              <div v-if="detail.qualifications?.length" class="rv-chip-list">
                <span
                  v-for="qual in detail.qualifications"
                  :key="qual.id"
                  class="rv-chip"
                  :class="qual.status === '已批准' ? 'ok' : 'warn'"
                >
                  {{ qual.type_label }} · {{ qual.qualification_no }} · {{ qual.status }}
                </span>
              </div>
              <p v-else class="rv-sub">该结果尚未登记管理员批准的独立资格。</p>
              <ul class="rv-scope">
                <li v-for="scope in currentScope" :key="scope">{{ scope }}</li>
              </ul>
              <div class="rv-action-stack">
                <button
                  v-if="!detail.id"
                  class="btn primary"
                  data-testid="rv-detail-accept"
                  type="button"
                  :disabled="actionLoading === 'detail-accept'"
                  @click="acceptLocation(detail.location || detail)"
                >
                  提交 R20 式补验受理（不指定凭据）
                </button>
                <template v-else>
                  <button
                    v-if="detail.status === '办理中断'"
                    class="btn primary"
                    data-testid="rv-recover"
                    type="button"
                    :disabled="!!actionLoading"
                    @click="recoverDetail"
                  >
                    恢复办理
                  </button>
                  <button
                    v-if="['已受理', '时间戳补验待核', '凭据已选定', '待时间戳续办'].includes(detail.status)"
                    class="btn"
                    data-testid="rv-interrupt"
                    type="button"
                    :disabled="!!actionLoading"
                    @click="interruptDetail"
                  >
                    标记迟到中断
                  </button>
                  <button
                    v-if="detail.status !== '已生效' && detail.status !== '不予补验'"
                    class="btn primary"
                    data-testid="rv-resume"
                    type="button"
                    :disabled="!!actionLoading"
                    @click="resumeDetail"
                  >
                    时间戳凭查找凭证续办
                  </button>
                </template>
              </div>
            </section>
          </div>

          <section class="rv-card rv-section">
            <h4>时间凭据与迟到证明</h4>
            <div class="table-scroll rv-inner-table">
              <table class="data-table">
                <thead>
                  <tr>
                    <th>凭据编号</th>
                    <th>类型</th>
                    <th>记载时间</th>
                    <th>送达时间</th>
                    <th>来源</th>
                    <th>资格</th>
                    <th>采用</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="evidence in detail.evidence || []" :key="evidence.id">
                    <td>{{ evidence.evidence_no }}</td>
                    <td>{{ evidence.kind }}</td>
                    <td>{{ evidence.evidence_time || '—' }}</td>
                    <td>{{ evidence.delivered_at || '—' }}{{ evidence.is_late ? '（迟到）' : '' }}</td>
                    <td>
                      <span class="rv-pill" :class="evidence.source_confirmed ? 'ok' : 'warn'">
                        {{ evidence.status }}
                      </span>
                    </td>
                    <td>{{ evidence.qualification_type || '—' }}</td>
                    <td>
                      <button
                        v-if="detail.id && detail.status !== '已生效' && detail.status !== '不予补验'"
                        class="link"
                        :data-testid="`rv-select-${evidence.evidence_no}`"
                        type="button"
                        :disabled="actionLoading === `select-${evidence.id}`"
                        @click="selectEvidence(evidence)"
                      >
                        采用此来源
                      </button>
                      <span v-else-if="detail.adoption?.evidence_id === evidence.id" class="rv-pill ok">已采用</span>
                      <span v-else>—</span>
                    </td>
                  </tr>
                  <tr v-if="!(detail.evidence || []).length">
                    <td colspan="7" class="empty-state">暂无关联凭据或证明。</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </section>

          <section class="rv-adoption" :class="detail.adoption ? 'ok' : 'pending'" data-testid="rv-adoption">
            <h4>详情页实际关联的采用依据（不能混拼）</h4>
            <template v-if="detail.adoption">
              <div class="rv-adoption-grid">
                <div><span>采用路径</span><strong>{{ detail.adoption.basis_label }}</strong></div>
                <div><span>采用时间</span><strong>{{ detail.adoption.time }}</strong></div>
                <div><span>凭据</span><strong>{{ detail.adoption.evidence_no }}</strong></div>
                <div><span>独立资格</span><strong>{{ detail.adoption.qualification_no }}</strong></div>
                <div><span>证书/结果</span><strong>{{ detail.adoption.certificate_no }} / {{ detail.adoption.result_no }}</strong></div>
                <div><span>查找凭证</span><code>{{ detail.adoption.lookup_credential }}</code></div>
              </div>
              <p v-if="detail.source_snapshot" class="rv-frozen" data-testid="rv-frozen-snapshot">
                原补验已生效，来源快照已于 {{ detail.source_snapshot.frozen_at }} 冻结；
                后续另一轮证明不会改写上述时间和凭据。
              </p>
            </template>
            <p v-else>
              尚未显式选定唯一时间凭据。系统不会把“未确认来源的原签章”与新补送证明拼成为已补验；
              无已确认来源时，时间戳续办保持待核。
            </p>
          </section>

          <section v-if="detail.status === '待复核'" class="rv-card rv-section rv-review-box">
            <h4>待复核结论</h4>
            <label class="rv-review-input">
              <span>复核意见</span>
              <input v-model="reviewRemark" data-testid="rv-review-remark" placeholder="核对采用时间与来源后填写" />
            </label>
            <div class="page-actions">
              <button class="btn primary" data-testid="rv-approve" type="button" :disabled="!!actionLoading" @click="reviewDetail('approve')">
                复核通过并生效
              </button>
              <button class="btn" data-testid="rv-reject" type="button" :disabled="!!actionLoading" @click="reviewDetail('reject')">
                不予补验
              </button>
            </div>
          </section>

          <section v-if="detail.status === '已生效' && detail.id" class="rv-card rv-section">
            <h4>登记另一轮独立证明</h4>
            <p class="rv-sub">用于验证原案件回查时间仍与冻结依据相配；新记录会独立检索，不覆盖原来源。</p>
            <div class="rv-round-form">
              <label><span>新结果编号</span><input v-model="newRoundNo" data-testid="rv-round-result" /></label>
              <label><span>证书编号</span><input v-model="newRoundCert" data-testid="rv-round-cert" /></label>
              <label><span>签章时间</span><input v-model="newRoundTime" type="datetime-local" data-testid="rv-round-time" /></label>
              <button class="btn primary" data-testid="rv-register-round" type="button" :disabled="!!actionLoading" @click="registerRound">
                登记另一轮
              </button>
            </div>
          </section>

          <section v-if="detail.events?.length" class="rv-card rv-section">
            <h4>办理时间线</h4>
            <ol class="rv-timeline">
              <li v-for="event in detail.events" :key="event.at + event.type + event.message">
                <time>{{ event.at }}</time>
                <div>
                  <strong>{{ event.actor || 'system' }}</strong>
                  <p>{{ event.message }}</p>
                </div>
              </li>
            </ol>
          </section>
        </template>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import { rvApi, type RvActionResult, type RvRecord } from '@/api/reverification'

type TabKey = 'search' | 'queue' | 'cases'

const tab = ref<TabKey>('search')
const loading = ref(false)
const detailLoading = ref(false)
const actionLoading = ref('')
const errorMessage = ref('')
const notice = ref('')

const filters = reactive({
  certificate_no: 'CERT-REV-SAME',
  start_time: '2026-12-01T10:00',
  end_time: '2026-12-01T10:01',
  verify_conclusion: '验签通过',
  result_no: '',
  time_field: 'any',
})

const locations = ref<RvRecord[]>([])
const locationTotal = ref(0)
const queue = ref<RvRecord[]>([])
const queueTotal = ref(0)
const cases = ref<RvRecord[]>([])
const detail = ref<RvRecord | null>(null)
const reviewRemark = ref('')
const newRoundNo = ref('R31')
const newRoundCert = ref('CERT-REV-SAME')
const newRoundTime = ref('2026-12-03T10:00')

const effectiveCount = computed(() => cases.value.filter((item) => item.status === '已生效').length)

const currentScope = computed<string[]>(() => {
  const adoption = detail.value?.adoption
  if (!adoption) {
    return ['按证书、时间区间和结论定位原签章', '等待已确认的时间凭据或证明', '未选定来源前不能签出']
  }
  if (adoption.basis === 'original_time') {
    return ['复核原记录时间', '沿用先前时间戳凭据', '生成旧时间复核结果', '进入待复核清单']
  }
  if (adoption.basis === 'corrected_time') {
    return ['核对更正后签章时间', '沿用新补送凭据', '生成更正后证明结果', '进入待复核清单']
  }
  return ['按显式选定凭据办理', '进入待复核清单']
})

function conclusionClass(value: unknown): string {
  if (value === '验签通过') return 'ok'
  if (value === '验签失败') return 'bad'
  return 'warn'
}

function caseStatusClass(status: unknown): string {
  if (status === '已生效') return 'ok'
  if (status === '待复核') return 'info'
  if (status === '不予补验') return 'bad'
  if (status === '时间戳补验待核' || status === '办理中断') return 'warn'
  return 'muted'
}

async function runSearch(): Promise<void> {
  loading.value = true
  errorMessage.value = ''
  try {
    const page = await rvApi.searchLocations({ ...filters })
    locations.value = page.items
    locationTotal.value = page.total
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '定位检索失败'
  } finally {
    loading.value = false
  }
}

async function loadQueue(): Promise<void> {
  const page = await rvApi.reviewQueue()
  queue.value = page.items
  queueTotal.value = page.total
}

async function loadCases(): Promise<void> {
  const page = await rvApi.listCases({ size: '100' })
  cases.value = page.items
}

async function refreshAll(): Promise<void> {
  errorMessage.value = ''
  try {
    await Promise.all([runSearch(), loadQueue(), loadCases()])
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '数据刷新失败'
  }
}

async function switchTab(next: TabKey): Promise<void> {
  tab.value = next
  try {
    if (next === 'queue') await loadQueue()
    if (next === 'cases') await loadCases()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '清单读取失败'
  }
}

function resetFilters(): void {
  filters.certificate_no = ''
  filters.start_time = ''
  filters.end_time = ''
  filters.verify_conclusion = ''
  filters.result_no = ''
  filters.time_field = 'any'
  void runSearch()
}

async function seedScenario(): Promise<void> {
  actionLoading.value = 'seed'
  errorMessage.value = ''
  notice.value = ''
  try {
    const result = await rvApi.seedScenario(false)
    notice.value = result.message
    tab.value = 'search'
    await refreshAll()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '场景载入失败'
  } finally {
    actionLoading.value = ''
  }
}

function closeDetail(): void {
  detail.value = null
  reviewRemark.value = ''
}

async function openLocation(row: RvRecord): Promise<void> {
  detailLoading.value = true
  detail.value = {
    id: null,
    result_no: row.result_no,
    status: '未提交受理',
    location: row,
    evidence: [],
    qualifications: [],
    events: [],
  }
  try {
    const page = await rvApi.listCases({ result_no: String(row.result_no), size: '10' })
    const latest = page.items[0]
    if (latest) detail.value = await rvApi.getCase(latest.id)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '案件详情读取失败'
  } finally {
    detailLoading.value = false
  }
}

async function openCase(caseId: number | string): Promise<void> {
  detailLoading.value = true
  try {
    detail.value = await rvApi.getCase(caseId)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '案件详情读取失败'
  } finally {
    detailLoading.value = false
  }
}

function applyActionResult(result: RvActionResult): void {
  if (!result.ok) {
    errorMessage.value = result.message || '操作未通过业务校验'
    if (result.entry) detail.value = result.entry as RvRecord
    else if (result.case) detail.value = result.case
    return
  }
  notice.value = result.message || '操作完成'
  errorMessage.value = ''
  if (result.entry) detail.value = result.entry as RvRecord
  else if (result.case) detail.value = result.case
  else if ((result as RvRecord).old_case) detail.value = (result as RvRecord).old_case as RvRecord
  void Promise.all([loadQueue(), loadCases(), runSearch()])
}

async function runNamedAction(key: string, action: () => Promise<RvActionResult>): Promise<void> {
  actionLoading.value = key
  errorMessage.value = ''
  notice.value = ''
  try {
    applyActionResult(await action())
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  } finally {
    actionLoading.value = ''
  }
}

function acceptLocation(row: RvRecord): void {
  const resultNo = String(row.result_no ?? detail.value?.result_no ?? '')
  const lookup = String(row.lookup_credential ?? detail.value?.location?.lookup_credential ?? '')
  void runNamedAction(`accept-${resultNo}`, () =>
    rvApi.createCase({ result_no: resultNo, accepted_by: '补验员工作台', lookup_credential: lookup }),
  )
}

function selectEvidence(evidence: RvRecord): void {
  if (!detail.value?.id) return
  void runNamedAction(`select-${evidence.id}`, () =>
    rvApi.selectEvidence(detail.value!.id, String(evidence.evidence_no ?? evidence.id)),
  )
}

function resumeDetail(): void {
  if (!detail.value?.id) return
  const lookup = detail.value.location?.lookup_credential || detail.value.adoption?.lookup_credential
  void runNamedAction(`resume-${detail.value.id}`, () =>
    rvApi.resumeCase(detail.value!.id, {
      lookup_credential: lookup,
      actor: '补验员工作台/时间戳服务',
    }),
  )
}

function reviewDetail(decision: 'approve' | 'reject'): void {
  if (!detail.value?.id) return
  void runNamedAction(`review-${decision}-${detail.value.id}`, () =>
    rvApi.reviewCase(detail.value!.id, decision, reviewRemark.value),
  )
}

function interruptDetail(): void {
  if (!detail.value?.id) return
  void runNamedAction(`interrupt-${detail.value.id}`, () =>
    rvApi.interruptCase(detail.value!.id, '迟到证明导致办理中断，恢复后仍可按结果编号检索原时间区间'),
  )
}

function recoverDetail(): void {
  if (!detail.value?.id) return
  void runNamedAction(`recover-${detail.value.id}`, () => rvApi.recoverCase(detail.value!.id))
}

function registerRound(): void {
  if (!detail.value?.id) return
  const resultNo = newRoundNo.value.trim() || `R-ROUND-${detail.value.result_no}`
  const time = newRoundTime.value || new Date().toISOString()
  void runNamedAction(`round-${detail.value.id}`, () =>
    rvApi.registerNewRound(detail.value!.id, {
      result_no: resultNo,
      certificate_no: newRoundCert.value || detail.value?.certificate_no || detail.value?.location?.certificate_no,
      signed_at: time,
      verify_conclusion: '验签通过',
      round_id: 'ROUND-AFTER-EFFECTIVE',
      evidence: {
        evidence_no: `TS-${resultNo}`,
        kind: 'old_timestamp',
        credential: `TOKEN-${resultNo}`,
        evidence_time: time,
        source_confirmed: true,
      },
    }),
  )
}

onMounted(async () => {
  await refreshAll()
  // 全新环境首次打开时自动准备可直接检索的 R20/R21 验收场景；
  // 已有任何定位或案件时不重置、不覆盖验收数据。
  if (locationTotal.value === 0 && cases.value.length === 0) {
    try {
      await seedScenario()
    } catch {
      // refreshAll 已展示后端不可用等错误，保留空态和手动载入按钮。
    }
  }
})
</script>

<style scoped>
.rv-page {
  --rv-ok: #16794c;
  --rv-warn: #b25e09;
  --rv-bad: #b42318;
  --rv-info: #1f6feb;
}
.rv-tabs {
  display: flex;
  gap: 8px;
  margin: 4px 0 14px;
  flex-wrap: wrap;
}
.rv-tab {
  border: 1px solid var(--border);
  background: #fff;
  border-radius: 999px;
  padding: 8px 16px;
  cursor: pointer;
  font: inherit;
  min-height: 40px;
}
.rv-tab.active {
  background: #173c32;
  border-color: #173c32;
  color: #fff;
  font-weight: 700;
}
.rv-badge {
  display: inline-grid;
  place-items: center;
  min-width: 20px;
  height: 20px;
  padding: 0 6px;
  border-radius: 999px;
  background: #e6ede7;
  color: #173c32;
  font-size: 12px;
  margin-left: 4px;
}
.rv-tab.active .rv-badge {
  background: #dce9cc;
  color: #163e32;
}
.rv-message {
  margin: 8px 0 12px;
  padding: 10px 12px;
  border-radius: 8px;
  font-size: 13px;
}
.rv-message.error {
  background: #fef3f2;
  border: 1px solid #fecdca;
  color: var(--rv-bad);
}
.rv-message.success {
  background: #ecfdf3;
  border: 1px solid #abefc6;
  color: var(--rv-ok);
}
.rv-filter {
  align-items: flex-end;
}
.rv-filter select,
.rv-review-input input,
.rv-round-form input {
  width: 100%;
  border: 1px solid #9eafa4;
  border-radius: 6px;
  padding: 8px;
  font: inherit;
  background: #fff;
}
.rv-table .rv-strong {
  font-weight: 700;
  white-space: nowrap;
}
.rv-sub {
  color: var(--muted);
  font-size: 12px;
  margin: 2px 0;
}
.rv-pill {
  display: inline-block;
  padding: 3px 9px;
  border-radius: 999px;
  font-size: 12px;
  white-space: nowrap;
  background: #eef2f0;
  color: #344e40;
}
.rv-pill.ok {
  background: #ecfdf3;
  color: var(--rv-ok);
}
.rv-pill.warn {
  background: #fffaeb;
  color: var(--rv-warn);
}
.rv-pill.bad {
  background: #fef3f2;
  color: var(--rv-bad);
}
.rv-pill.info {
  background: #eff8ff;
  color: var(--rv-info);
}
.rv-pill.muted {
  background: #f1f3f5;
  color: #667085;
}
.rv-modal {
  width: min(1040px, 100%);
  padding: 0;
  overflow: hidden;
}
.rv-modal-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  padding: 18px 20px;
  border-bottom: 1px solid var(--border);
  background: #f8faf8;
}
.rv-modal-head h3 {
  margin: 0;
  font-size: 20px;
}
.rv-modal > template {
  display: block;
}
.rv-loading {
  padding: 24px;
  color: var(--muted);
}
.rv-detail-grid {
  display: grid;
  grid-template-columns: 1.2fr 1fr;
  gap: 14px;
  padding: 18px 20px 0;
}
.rv-card {
  border: 1px solid var(--border);
  border-radius: 10px;
  background: #fff;
  padding: 14px;
  min-width: 0;
}
.rv-section {
  margin: 14px 20px 0;
}
.rv-card h4,
.rv-adoption h4 {
  margin: 0 0 10px;
  font-size: 15px;
  color: #173c32;
}
.rv-dl {
  display: grid;
  grid-template-columns: 118px 1fr;
  gap: 7px 10px;
  margin: 0;
  font-size: 13px;
}
.rv-dl dt {
  color: var(--muted);
}
.rv-dl dd {
  margin: 0;
  overflow-wrap: anywhere;
}
.rv-chip-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 10px;
}
.rv-chip {
  border-radius: 999px;
  padding: 4px 10px;
  font-size: 12px;
  background: #eef2f0;
}
.rv-chip.ok {
  background: #ecfdf3;
  color: var(--rv-ok);
}
.rv-chip.warn {
  background: #fffaeb;
  color: var(--rv-warn);
}
.rv-scope {
  margin: 0 0 12px;
  padding-left: 18px;
  color: #42544b;
  font-size: 13px;
  line-height: 1.7;
}
.rv-action-stack {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.rv-inner-table {
  border: 0;
}
.rv-inner-table .data-table th,
.rv-inner-table .data-table td {
  padding: 8px;
  font-size: 12px;
}
.rv-adoption {
  margin: 14px 20px 0;
  border-radius: 10px;
  padding: 14px 16px;
  border: 1px solid;
}
.rv-adoption.ok {
  background: #f3fbf6;
  border-color: #abefc6;
}
.rv-adoption.pending {
  background: #fffaeb;
  border-color: #fedf89;
}
.rv-adoption-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 10px 16px;
  font-size: 13px;
}
.rv-adoption-grid span {
  display: block;
  color: var(--muted);
  font-size: 12px;
  margin-bottom: 3px;
}
.rv-frozen {
  margin: 12px 0 0;
  padding: 9px 11px;
  border-radius: 8px;
  background: #e6ede7;
  color: #163e32;
  font-size: 12px;
}
.rv-review-box {
  background: #f8faf8;
}
.rv-review-input {
  display: block;
  margin-bottom: 10px;
}
.rv-review-input span,
.rv-round-form label span {
  display: block;
  font-size: 12px;
  color: var(--muted);
  margin-bottom: 4px;
}
.rv-round-form {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr)) auto;
  gap: 10px;
  align-items: end;
}
.rv-timeline {
  list-style: none;
  margin: 0;
  padding: 0;
  max-height: 260px;
  overflow-y: auto;
}
.rv-timeline li {
  display: grid;
  grid-template-columns: 170px 1fr;
  gap: 10px;
  padding: 8px 0;
  border-bottom: 1px solid #eef2f0;
  font-size: 12px;
}
.rv-timeline time {
  color: var(--muted);
  font-family: 'IBM Plex Mono', monospace;
}
.rv-timeline p {
  margin: 3px 0 0;
  line-height: 1.6;
}
.rv-modal .page-actions {
  padding: 14px 20px 20px;
}
@media (max-width: 860px) {
  .rv-detail-grid {
    grid-template-columns: 1fr;
  }
  .rv-round-form {
    grid-template-columns: 1fr;
  }
  .rv-timeline li {
    grid-template-columns: 1fr;
  }
}
</style>
