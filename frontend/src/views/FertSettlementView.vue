<template>
  <section class="page fert-page" data-testid="fert-settlement-view">
    <header class="page-head">
      <div>
        <h2>施肥结算 · 地块用肥结算单</h2>
        <p class="page-desc">
          现场实用回执只核对本地块与肥料批号，断网重进仍可按结算单对上实际使用量；
          地块负责人凭结算单安排第二次施用，可授权量按办理时仍可落实的额度核定。
        </p>
      </div>
      <div class="page-actions">
        <RouterLink class="btn" to="/plot" data-testid="back-to-plot-ledger">返回地块台账</RouterLink>
        <button class="btn primary" data-testid="fert-refresh" type="button" :disabled="loading" @click="loadState">
          {{ loading ? '读取中…' : '刷新查核' }}
        </button>
      </div>
    </header>

    <div class="fert-toolbar panel">
      <label class="fert-field">
        <span>地块（来自地块台账）</span>
        <select v-model="selectedPlot" data-testid="fert-plot-select" @change="onPlotChange">
          <option value="" disabled>请选择地块</option>
          <option v-for="plot in plots" :key="String(plot.id)" :value="plotOptionValue(plot)">
            {{ plot['地块编号'] || plot['登记编号'] }}（登记号 {{ plot['登记编号'] || '—' }} · 负责人 {{ plot['负责人'] || '—' }}）
          </option>
          <option v-if="rawPlotRef && !plotMatchesRaw" :value="rawPlotRef">{{ rawPlotRef }}（台账外叫法）</option>
        </select>
      </label>
      <label class="fert-field">
        <span>批号（可选，缩小查核范围）</span>
        <input v-model="query.batch" list="fert-batch-options" data-testid="fert-batch-filter" placeholder="如 FERT-BATCH-20261205-EAST" />
        <datalist id="fert-batch-options">
          <option v-for="b in batchOptions" :key="b" :value="b"></option>
        </datalist>
      </label>
      <label class="fert-field">
        <span>施肥日期（当日时段）</span>
        <input v-model="query.date" type="date" data-testid="fert-date-filter" />
      </label>
    </div>

    <p v-if="banner.text" class="fert-banner" :class="banner.type === 'ok' ? 'ok' : 'err'" role="status" data-testid="fert-banner">
      {{ banner.text }}
    </p>

    <div v-if="!selectedPlot" class="panel fert-empty">
      请先在上方选择地块；也可以从「地块台账」每行的「施肥安排」入口进入本地块工作台。
    </div>

    <template v-else>
      <!-- 三个可分别查核的数字 + 办理时可授权量 -->
      <div class="stat-row fert-metrics">
        <article v-for="card in accountCards" :key="String(card.批号 ?? 'account')" class="stat-card"
                 :data-testid="`fert-account-card-${card.批号 ?? 'all'}`">
          <span class="stat-label">{{ card.地块 }} · 批号 {{ card.批号 || '全部' }}</span>
          <div class="metric-grid">
            <div class="metric">
              <span>调整前批准</span>
              <strong data-testid="metric-approved-before">{{ fmt(card.调整前批准) }}<em>kg</em></strong>
            </div>
            <div class="metric">
              <span>使用量（第一次结算口径）</span>
              <strong data-testid="metric-used">{{ fmt(card.使用量) }}<em>kg</em></strong>
            </div>
            <div class="metric">
              <span>调整后剩余</span>
              <strong data-testid="metric-remaining">{{ fmt(card.调整后剩余) }}<em>kg</em></strong>
            </div>
            <div class="metric">
              <span>办理时可授权余量</span>
              <strong class="highlight" data-testid="metric-available">{{ fmt(card.可授权余量) }}<em>kg</em></strong>
            </div>
          </div>
          <p class="metric-sub">
            累计实用 {{ fmt(card.累计使用量) }}kg · 待录未用 {{ fmt(card.待录未用量) }}kg ·
            已正式安排 {{ fmt(card.已安排用量) }}kg · 草稿安排 {{ fmt(card.草稿安排用量) }}kg ·
            结算状态：{{ card.结算状态 }}
          </p>
        </article>
      </div>

      <div class="fert-columns">
        <!-- 左列：回执 + 更正 -->
        <div class="fert-col">
          <section class="panel" data-testid="receipt-panel">
            <h3>① 结算施肥回执（现场实用凭据）</h3>
            <p class="panel-hint">回执只核对本地块与批号；同一张回执重提只结算一次；待录未用记录不计入使用量。</p>
            <form class="fert-form" @submit.prevent="submitReceipt(false)">
              <label class="fert-field">
                <span>回执编号（留空自动生成；重提请带同一编号）</span>
                <input v-model="receiptForm.回执编号" data-testid="receipt-回执编号" placeholder="如 RCV-EAST-001" />
              </label>
              <div class="fert-form-row">
                <label class="fert-field">
                  <span>批号 *</span>
                  <input v-model="receiptForm.批号" data-testid="receipt-批号" required placeholder="肥料批号" />
                </label>
                <label class="fert-field">
                  <span>实际用量（公斤）*</span>
                  <input v-model="receiptForm.实际用量" data-testid="receipt-实际用量" required inputmode="decimal" placeholder="如 9" />
                </label>
              </div>
              <div class="fert-form-row">
                <label class="fert-field">
                  <span>施肥日期</span>
                  <input v-model="receiptForm.施肥日期" type="date" data-testid="receipt-施肥日期" />
                </label>
                <label class="fert-field">
                  <span>关联申请编号（可选）</span>
                  <input v-model="receiptForm.申请编号" data-testid="receipt-申请编号" placeholder="如 FAPP-EAST-01" />
                </label>
                <label class="fert-field">
                  <span>操作人</span>
                  <input v-model="receiptForm.操作人" data-testid="receipt-操作人" placeholder="现场填报人" />
                </label>
              </div>
              <div class="page-actions">
                <button class="btn primary" type="submit" data-testid="receipt-submit" :disabled="busy">提交实用回执并结算</button>
                <button class="btn" type="button" data-testid="receipt-draft-submit" :disabled="busy" @click="submitReceipt(true)">
                  暂存待录（不冒充实用）
                </button>
              </div>
            </form>

            <div class="table-scroll">
              <table class="data-table">
                <thead>
                  <tr><th>回执编号</th><th>批号</th><th>实际用量</th><th>状态</th><th>申请编号</th><th>结算单</th><th>操作人</th><th>操作</th></tr>
                </thead>
                <tbody>
                  <tr v-for="row in state?.receipts ?? []" :key="String(row.id)" :data-testid="`receipt-row-${row.id}`">
                    <td>{{ row['回执编号'] }}</td>
                    <td>{{ row['批号'] }}</td>
                    <td>{{ fmt(row['实际用量']) }} kg</td>
                    <td><span class="badge" :class="receiptBadgeClass(row)">{{ statusOf(row) }}</span></td>
                    <td>{{ row['申请编号'] || '—' }}</td>
                    <td>{{ row['结算单号'] || '—' }}</td>
                    <td>{{ row['操作人'] || '—' }}</td>
                    <td class="row-actions">
                      <button v-if="isDraftStatus(row)" class="link" type="button"
                              :data-testid="`receipt-report-${row.id}`" :disabled="busy"
                              @click="reportDraftReceipt(Number(row.id))">上报为实用</button>
                      <span v-else class="muted">已结算</span>
                    </td>
                  </tr>
                  <tr v-if="!(state?.receipts ?? []).length"><td colspan="8" class="empty-state">暂无回执</td></tr>
                </tbody>
              </table>
            </div>
          </section>

          <section class="panel" data-testid="adjust-panel">
            <h3>② 负责人更正剩余额度</h3>
            <p class="panel-hint">
              针对第一次批准
              <strong>{{ originalApproval ? originalApproval['申请编号'] : '（暂无第一次批准）' }}</strong>
              （调整前批准 {{ originalApproval ? fmt(originalApproval['批准用量']) : '—' }} kg）。
              更正值单独留痕，不覆盖使用量与调整前批准。
            </p>
            <form class="fert-form" @submit.prevent="submitAdjust">
              <div class="fert-form-row">
                <label class="fert-field">
                  <span>更正后剩余额度（公斤）*</span>
                  <input v-model="adjustForm.调整后剩余" data-testid="adjust-剩余额度" required inputmode="decimal" placeholder="如 5" />
                </label>
                <label class="fert-field">
                  <span>负责人</span>
                  <input v-model="adjustForm.负责人" data-testid="adjust-负责人" placeholder="地块负责人" />
                </label>
              </div>
              <label class="fert-field">
                <span>更正原因</span>
                <input v-model="adjustForm.原因" data-testid="adjust-原因" placeholder="如现场盘点核减" />
              </label>
              <div class="page-actions">
                <button class="btn primary" type="submit" data-testid="adjust-submit" :disabled="busy || !originalApproval">
                  确认更正到该剩余量
                </button>
              </div>
            </form>
            <div class="table-scroll">
              <table class="data-table">
                <thead><tr><th>更正单号</th><th>调整前批准</th><th>调整前剩余</th><th>更正后剩余</th><th>核减</th><th>负责人</th><th>时间</th><th>原因</th></tr></thead>
                <tbody>
                  <tr v-for="a in state?.adjustments ?? []" :key="String(a.id)" :data-testid="`adjust-row-${a.id}`">
                    <td>{{ a['调整单号'] }}</td>
                    <td>{{ fmt(a['调整前批准']) }}</td>
                    <td>{{ fmt(a['调整前剩余']) }}</td>
                    <td><strong>{{ fmt(a['更正后剩余']) }}</strong></td>
                    <td>{{ fmt(a['核减数量']) }}</td>
                    <td>{{ a['负责人'] }}</td>
                    <td>{{ a['调整时间'] }}</td>
                    <td>{{ a['更正原因'] || '—' }}</td>
                  </tr>
                  <tr v-if="!(state?.adjustments ?? []).length"><td colspan="8" class="empty-state">暂无更正记录</td></tr>
                </tbody>
              </table>
            </div>
          </section>
        </div>

        <!-- 右列：时段 + 第二次安排 + 结算单 + 批准 -->
        <div class="fert-col">
          <section class="panel" data-testid="slot-panel">
            <h3>当日施肥时段保留</h3>
            <div class="table-scroll">
              <table class="data-table">
                <thead><tr><th>时段编号</th><th>时段</th><th>时间</th><th>序号</th><th>保留状态</th><th>保留申请</th><th>值班员</th></tr></thead>
                <tbody>
                  <tr v-for="s in state?.slots ?? []" :key="String(s.id)" :data-testid="`slot-row-${s.id}`">
                    <td>{{ s['时段编号'] }}</td>
                    <td>{{ s['时段名称'] || s['时段'] }}</td>
                    <td>{{ s['开始时间'] }}-{{ s['结束时间'] }}</td>
                    <td>{{ s['序号'] }}</td>
                    <td><span class="badge" :class="s['保留状态'] === '已保留' ? 'ok' : 'muted'">{{ s['保留状态'] || statusOf(s) }}</span></td>
                    <td>{{ s['保留申请编号'] || '—' }}</td>
                    <td>{{ s['值班员'] || '—' }}</td>
                  </tr>
                  <tr v-if="!(state?.slots ?? []).length"><td colspan="7" class="empty-state">该日期暂无时段，可在下方登记</td></tr>
                </tbody>
              </table>
            </div>
            <form class="fert-form slot-form" @submit.prevent="submitSlot">
              <div class="fert-form-row">
                <label class="fert-field"><span>时段编号（留空自动）</span>
                  <input v-model="slotForm.时段编号" data-testid="slot-编号" placeholder="SLOT-…" /></label>
                <label class="fert-field"><span>时段名称 *</span>
                  <input v-model="slotForm.时段名称" data-testid="slot-名称" required placeholder="如 当日最后施肥时段" /></label>
                <label class="fert-field"><span>序号</span>
                  <input v-model="slotForm.序号" type="number" data-testid="slot-序号" placeholder="4" /></label>
              </div>
              <div class="fert-form-row">
                <label class="fert-field"><span>开始时间</span>
                  <input v-model="slotForm.开始时间" data-testid="slot-开始" placeholder="16:00" /></label>
                <label class="fert-field"><span>结束时间</span>
                  <input v-model="slotForm.结束时间" data-testid="slot-结束" placeholder="18:00" /></label>
                <label class="fert-field"><span>值班员</span>
                  <input v-model="slotForm.值班员" data-testid="slot-值班员" placeholder="值班员" /></label>
              </div>
              <button class="btn" type="submit" data-testid="slot-submit" :disabled="busy">登记时段</button>
            </form>
          </section>

          <section class="panel" data-testid="arrange-panel">
            <h3>③ 凭地块用肥结算单办理第二次安排</h3>
            <p class="panel-hint">
              办理时只按仍可落实的量授权（当前可授权余量
              <strong data-testid="arrange-available-hint">{{ activeAvailable }}</strong> kg）。
              第一张回执未到也可先「开始提交」占住时段，回执结算后再凭单正式办理。
            </p>
            <form class="fert-form" @submit.prevent="submitArrangement(false)">
              <div class="fert-form-row">
                <label class="fert-field grow">
                  <span>地块用肥结算单 *</span>
                  <select v-model="arrangeForm.结算单号" data-testid="arrange-结算单号">
                    <option value="" disabled>选择已结算单</option>
                    <option v-for="v in settledVouchers" :key="String(v.id)" :value="String(v['结算单号'])">
                      {{ v['结算单号'] }} · {{ v['批号'] }} · 实用 {{ fmt(v['实用量']) }}kg
                    </option>
                  </select>
                </label>
                <label class="fert-field">
                  <span>安排用量（公斤）*</span>
                  <input v-model="arrangeForm.安排用量" data-testid="arrange-用量" required inputmode="decimal"
                         :placeholder="`≤ ${activeAvailable}`" />
                </label>
              </div>
              <div class="fert-form-row">
                <label class="fert-field grow">
                  <span>施肥时段（当日）</span>
                  <select v-model="arrangeForm.时段编号" data-testid="arrange-时段">
                    <option value="">不指定时段</option>
                    <option v-for="s in state?.slots ?? []" :key="String(s.id)" :value="String(s['时段编号'])">
                      {{ s['时段编号'] }} {{ s['时段名称'] || s['时段'] }}（{{ s['保留状态'] || statusOf(s) }}
                      {{ s['保留申请编号'] ? '→ ' + s['保留申请编号'] : '' }}）
                    </option>
                  </select>
                </label>
                <label class="fert-field">
                  <span>值班员</span>
                  <input v-model="arrangeForm.值班员" data-testid="arrange-值班员" placeholder="如 陈值" />
                </label>
              </div>
              <div class="page-actions">
                <button class="btn primary" type="submit" data-testid="arrange-submit" :disabled="busy">凭单正式办理</button>
                <button class="btn" type="button" data-testid="arrange-draft-submit" :disabled="busy" @click="submitArrangement(true)">
                  开始提交（先占时段，等回执）
                </button>
              </div>
            </form>

            <h4 class="sub-title">施肥批准 / 安排单</h4>
            <div class="table-scroll">
              <table class="data-table">
                <thead><tr><th>申请编号</th><th>次序</th><th>批号</th><th>批准</th><th>已实用</th><th>时段</th><th>时段保留</th><th>执行</th><th>状态</th><th>操作</th></tr></thead>
                <tbody>
                  <tr v-for="a in state?.approvals ?? []" :key="String(a.id)" :data-testid="`approval-row-${a.id}`">
                    <td>{{ a['申请编号'] }}</td>
                    <td>{{ a['次序'] }}</td>
                    <td>{{ a['批号'] }}</td>
                    <td>{{ fmt(a['批准用量']) }}</td>
                    <td>{{ fmt(a['已实用量']) }}</td>
                    <td>{{ a['时段'] || a['时段编号'] || '—' }}</td>
                    <td><span class="badge" :class="a['时段已保留'] ? 'ok' : 'muted'">{{ a['时段已保留'] ? '已保留' : '未保留' }}</span></td>
                    <td>{{ a['现场执行状态'] || '未下达' }}</td>
                    <td>{{ statusOf(a) }}</td>
                    <td class="row-actions">
                      <button v-if="canIssue(a)" class="link" type="button"
                              :data-testid="`approval-issue-${a.id}`" :disabled="busy" @click="issueApproval(Number(a.id))">
                        下达现场执行
                      </button>
                      <button v-if="isDraftStatus(a) && a['次序'] === '第二次'" class="link" type="button"
                              :data-testid="`arrangement-complete-${a.id}`" :disabled="busy" @click="completeDraft(a)">
                        凭单办理
                      </button>
                      <span v-if="!canIssue(a) && !(isDraftStatus(a) && a['次序'] === '第二次')" class="muted">—</span>
                    </td>
                  </tr>
                  <tr v-if="!(state?.approvals ?? []).length"><td colspan="10" class="empty-state">暂无批准/安排</td></tr>
                </tbody>
              </table>
            </div>
          </section>

          <section class="panel" data-testid="voucher-panel">
            <h3>地块用肥结算单（可恢复凭证）</h3>
            <div class="table-scroll">
              <table class="data-table">
                <thead><tr><th>结算单号</th><th>地块</th><th>批号</th><th>实用量</th><th>状态</th><th>关联申请</th><th>回执</th><th>结算时间</th></tr></thead>
                <tbody>
                  <tr v-for="v in state?.vouchers ?? []" :key="String(v.id)" :data-testid="`voucher-row-${v.id}`">
                    <td>{{ v['结算单号'] }}</td>
                    <td>{{ v['地块'] }}</td>
                    <td>{{ v['批号'] }}</td>
                    <td><strong>{{ fmt(v['实用量']) }} kg</strong></td>
                    <td><span class="badge ok">{{ v['结算状态'] || statusOf(v) }}</span></td>
                    <td>{{ v['申请编号'] || '—' }}</td>
                    <td>{{ Array.isArray(v['回执编号列表']) ? (v['回执编号列表'] as unknown[]).join('、') : (v['回执编号'] || '—') }}</td>
                    <td>{{ v['结算时间'] }}</td>
                  </tr>
                  <tr v-if="!(state?.vouchers ?? []).length"><td colspan="8" class="empty-state">回执结算后在此生成结算单</td></tr>
                </tbody>
              </table>
            </div>
          </section>
        </div>
      </div>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'

import {
  adjustFertApproval,
  completeFertArrangement,
  createFertArrangement,
  createFertSlot,
  fetchFertState,
  issueFertApproval,
  listPlots,
  submitDraftFertReceipt,
  submitFertReceipt,
  type FertActionResult,
  type FertState,
} from '@/api/fert-settlement'
import type { EntryRow } from '@/data/types'

const props = defineProps<{ plotRef?: string }>()
const route = useRoute()

const plots = ref<EntryRow[]>([])
const selectedPlot = ref('')
const rawPlotRef = ref('')
const loading = ref(false)
const busy = ref(false)
const state = ref<FertState | null>(null)
const banner = reactive<{ type: 'ok' | 'err'; text: string }>({ type: 'ok', text: '' })

const today = () => {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

const query = reactive({ batch: '', date: today() })
const receiptForm = reactive({ 回执编号: '', 批号: '', 实际用量: '', 施肥日期: today(), 申请编号: '', 操作人: '' })
const adjustForm = reactive({ 调整后剩余: '', 原因: '', 负责人: '' })
const slotForm = reactive({ 时段编号: '', 时段名称: '', 开始时间: '', 结束时间: '', 序号: '', 值班员: '' })
const arrangeForm = reactive({ 结算单号: '', 安排用量: '', 时段编号: '', 值班员: '' })

const plotMatchesRaw = computed(() =>
  plots.value.some((p) => plotOptionValue(p) === rawPlotRef.value
    || String(p['登记编号'] ?? '') === rawPlotRef.value
    || String(p['地块编号'] ?? '') === rawPlotRef.value),
)

function plotOptionValue(plot: EntryRow): string {
  return String(plot['地块编号'] ?? plot['登记编号'] ?? plot.id)
}

const accountCards = computed<FertState[]>(() => {
  const s = state.value
  if (!s) return []
  if (s['批号']) return [s]
  return (s['批次账户'] ?? []).filter((a) => a && (a['批号'] || a['调整前批准'] || a['使用量']))
})

const primaryAccount = computed<FertState | null>(() => accountCards.value[0] ?? null)
const activeAvailable = computed(() => fmt(primaryAccount.value?.['可授权余量'] ?? 0))
const activeBatch = computed(() => query.batch || String(primaryAccount.value?.['批号'] ?? receiptForm.批号 ?? ''))

const originalApproval = computed<EntryRow | null>(() => {
  const rows = state.value?.approvals ?? []
  return rows.find((a) => a['次序'] === '第一次') ?? rows[0] ?? null
})

const settledVouchers = computed<EntryRow[]>(() =>
  (state.value?.vouchers ?? []).filter((v) => String(v['结算状态'] ?? v.status ?? '') === '已结算'))

const batchOptions = computed(() => {
  const set = new Set<string>()
  for (const a of state.value?.approvals ?? []) if (a['批号']) set.add(String(a['批号']))
  for (const v of state.value?.vouchers ?? []) if (v['批号']) set.add(String(v['批号']))
  if (query.batch) set.add(query.batch)
  return [...set]
})

function fmt(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  const n = Number(value)
  if (Number.isFinite(n)) return Number.isInteger(n) ? String(n) : n.toFixed(2).replace(/\.?0+$/, '')
  return String(value)
}

function statusOf(row: EntryRow): string {
  return String(row['状态'] ?? row.status ?? '—')
}

function isDraftStatus(row: EntryRow): boolean {
  return ['草稿', '待录', '待上报'].includes(statusOf(row))
}

function canIssue(row: EntryRow): boolean {
  return statusOf(row) === '待下达' && row['现场执行状态'] !== '已下达'
}

function receiptBadgeClass(row: EntryRow): string {
  const s = statusOf(row)
  if (['已回执', '已结算', '已上报', '实用已确认'].includes(s)) return 'ok'
  if (['待录', '草稿', '待上报'].includes(s)) return 'warn'
  return 'muted'
}

function showBanner(type: 'ok' | 'err', text: string) {
  banner.type = type
  banner.text = text
}

async function loadPlots() {
  const page = await listPlots()
  plots.value = page.items
  const ref = String(props.plotRef ?? (route.query.plot as string | undefined) ?? '')
  rawPlotRef.value = ref
  if (ref) {
    const matched = plots.value.find((p) =>
      String(p['登记编号'] ?? '') === ref || String(p['地块编号'] ?? '') === ref || String(p.id) === ref)
    selectedPlot.value = matched ? plotOptionValue(matched) : ref
  } else if (plots.value.length) {
    selectedPlot.value = plotOptionValue(plots.value[0])
  }
}

async function loadState() {
  if (!selectedPlot.value) {
    state.value = null
    return
  }
  loading.value = true
  try {
    const res = await fetchFertState(selectedPlot.value, query.batch || undefined, query.date || undefined)
    state.value = res.state
    if (!receiptForm.批号 && primaryAccount.value?.['批号']) {
      receiptForm.批号 = String(primaryAccount.value['批号'])
    }
    if (!arrangeForm.结算单号 && primaryAccount.value?.['结算单']) {
      arrangeForm.结算单号 = String((primaryAccount.value['结算单'] as EntryRow)['结算单号'] ?? '')
    }
  } catch (error) {
    showBanner('err', error instanceof Error ? error.message : '查核数据读取失败')
  } finally {
    loading.value = false
  }
}

function onPlotChange() {
  banner.text = ''
  void loadState()
}

async function runAction(action: () => Promise<FertActionResult>, successText?: string): Promise<boolean> {
  busy.value = true
  banner.text = ''
  try {
    const res = await action()
    if (res.ok === false) {
      showBanner('err', res.message || '业务办理未通过')
      return false
    }
    showBanner('ok', res.message || successText || '操作成功')
    if (res.state) state.value = res.state
    await loadState()
    return true
  } catch (error) {
    showBanner('err', error instanceof Error ? error.message : '操作失败')
    return false
  } finally {
    busy.value = false
  }
}

async function submitReceipt(draft: boolean) {
  if (!selectedPlot.value) {
    showBanner('err', '请先选择地块')
    return
  }
  if (!receiptForm.批号 || !receiptForm.实际用量) {
    showBanner('err', '回执必须填写批号与实际用量（回执只核对本地块和批号）')
    return
  }
  const payload: Record<string, string | boolean> = {
    地块: selectedPlot.value,
    批号: receiptForm.批号,
    实际用量: receiptForm.实际用量,
    施肥日期: receiptForm.施肥日期 || today(),
    操作人: receiptForm.操作人,
    草稿: draft,
  }
  if (receiptForm.回执编号) payload['回执编号'] = receiptForm.回执编号
  if (receiptForm.申请编号) payload['申请编号'] = receiptForm.申请编号
  const ok = await runAction(() => submitFertReceipt(payload), draft ? '回执已暂存为待录' : '回执已结算')
  if (ok && !draft) {
    receiptForm.回执编号 = ''
    receiptForm.实际用量 = ''
  }
}

async function reportDraftReceipt(id: number) {
  await runAction(() => submitDraftFertReceipt(id), '待录回执已上报为实用凭据')
}

async function submitAdjust() {
  if (!originalApproval.value) {
    showBanner('err', '该地块还没有第一次施肥批准，无法更正额度')
    return
  }
  if (adjustForm.调整后剩余 === '') {
    showBanner('err', '请填写更正后的剩余额度')
    return
  }
  await runAction(
    () => adjustFertApproval(Number(originalApproval.value!.id), {
      调整后剩余: adjustForm.调整后剩余,
      原因: adjustForm.原因,
      负责人: adjustForm.负责人,
    }),
    '剩余额度已更正并留痕',
  )
}

async function submitSlot() {
  if (!slotForm.时段名称) {
    showBanner('err', '请填写时段名称')
    return
  }
  await runAction(() => createFertSlot({
    施肥日期: query.date || today(),
    时段编号: slotForm.时段编号,
    时段名称: slotForm.时段名称,
    开始时间: slotForm.开始时间,
    结束时间: slotForm.结束时间,
    序号: slotForm.序号,
    值班员: slotForm.值班员,
  }), '施肥时段已登记')
  slotForm.时段编号 = ''
  slotForm.时段名称 = ''
  slotForm.序号 = ''
}

function arrangementPayload(draft: boolean): Record<string, string | boolean> {
  return {
    地块: selectedPlot.value,
    批号: activeBatch.value,
    结算单号: arrangeForm.结算单号,
    安排用量: arrangeForm.安排用量,
    时段编号: arrangeForm.时段编号,
    值班员: arrangeForm.值班员,
    施肥日期: query.date || today(),
    草稿: draft,
    开始提交: draft,
  }
}

async function submitArrangement(draft: boolean) {
  if (!arrangeForm.安排用量) {
    showBanner('err', '请填写第二次安排用量')
    return
  }
  if (!draft && !arrangeForm.结算单号) {
    showBanner('err', '第二次安排必须凭地块用肥结算单办理，请先选择结算单')
    return
  }
  await runAction(() => createFertArrangement(arrangementPayload(draft)),
    draft ? '已开始提交第二次安排（草稿占时段，等待第一张回执）' : '第二次安排已凭结算单办理')
}

async function completeDraft(row: EntryRow) {
  const voucherNo = arrangeForm.结算单号
    || settledVouchers.value.find((v) => String(v['批号']) === String(row['批号']))?.['结算单号']
    || settledVouchers.value[0]?.['结算单号']
  if (!voucherNo) {
    showBanner('err', '尚无已结算的地块用肥结算单，第一张实用回执出现后才能凭单办理')
    return
  }
  await runAction(() => completeFertArrangement(Number(row.id), { 结算单号: String(voucherNo) }),
    '第二次安排已凭结算单正式办理')
}

async function issueApproval(id: number) {
  await runAction(() => issueFertApproval(id), '现场执行已下达')
}

onMounted(async () => {
  await loadPlots()
  await loadState()
})
</script>

<style scoped>
.fert-page { --fert-green: #175849; }
.fert-toolbar { display: flex; flex-wrap: wrap; gap: 14px; align-items: flex-end; padding: 14px 16px; margin-bottom: 12px; }
.fert-field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); min-width: 180px; flex: 1; }
.fert-field.grow { flex: 2; }
.fert-field input, .fert-field select { border: 1px solid var(--border); border-radius: 6px; padding: 7px 9px; font-size: 13px; background: #fff; color: #1f2937; }
.panel { background: #fff; border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; margin-bottom: 14px; }
.panel h3 { margin: 0 0 6px; font-size: 15px; color: #123; }
.panel h4.sub-title { margin: 16px 0 8px; font-size: 13px; color: #334155; }
.panel-hint { margin: 0 0 12px; font-size: 12px; color: var(--muted); line-height: 1.6; }
.fert-empty { color: var(--muted); font-size: 13px; text-align: center; padding: 28px; }
.fert-banner { border-radius: 8px; padding: 10px 14px; font-size: 13px; margin: 0 0 12px; }
.fert-banner.ok { background: #e8f5ee; border: 1px solid #b7e0c8; color: #176b45; }
.fert-banner.err { background: #fdecea; border: 1px solid #f5c2c0; color: #b42318; }
.fert-metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 12px; }
.metric-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 10px; margin-top: 8px; }
.metric span { display: block; font-size: 11px; color: var(--muted); margin-bottom: 2px; }
.metric strong { font-size: 20px; color: #123; }
.metric strong.highlight { color: var(--fert-green); }
.metric strong em { font-size: 11px; font-style: normal; color: var(--muted); margin-left: 2px; }
.metric-sub { margin: 10px 0 0; font-size: 11px; color: var(--muted); line-height: 1.6; }
.fert-columns { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.15fr); gap: 14px; align-items: start; }
.fert-col { min-width: 0; }
.fert-form { display: flex; flex-direction: column; gap: 10px; margin: 10px 0 14px; }
.fert-form-row { display: flex; flex-wrap: wrap; gap: 10px; }
.slot-form { margin-top: 12px; border-top: 1px dashed var(--border); padding-top: 12px; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; white-space: nowrap; }
.badge.ok { background: #e8f5ee; color: #176b45; }
.badge.warn { background: #fff4e0; color: #9a5b00; }
.badge.muted { background: #eef2f7; color: #64748b; }
.muted { color: var(--muted); font-size: 12px; }
.data-table { min-width: 0; }
.data-table th, .data-table td { white-space: nowrap; }
@media (max-width: 1100px) { .fert-columns { grid-template-columns: 1fr; } }
</style>
