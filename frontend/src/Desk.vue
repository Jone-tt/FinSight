<script setup>
import { computed, ref, nextTick, onMounted } from 'vue'
import { people, available, request, modes, states, prepare, spark } from './research.js'
import { useLive } from './live.js'
import { topics } from './ideas.js'
import Report from './Report.vue'

const valid = code => /^[036]\d{5}$/.test(code)
const saved = localStorage.getItem('finsight.stock')
const code = ref(valid(saved) ? saved : '600519')
const draft = ref(code.value)
const runtime = ref(null)
const preview = ref(null)
const history = ref([])
const chosen = ref(null)
const problem = ref('')
const access = ref(false)
const password = ref('')
const question = ref('')
const box = ref(null)
const batch = ref(1)
const strategy = ref(3)
const selected = ref([])
const saving = ref(false)
const displayPrice = computed(() => preview.value?.quote?.price.toFixed(2) ?? '—')
const bars = computed(() => preview.value?.bars ?? [])
const points = computed(() => spark(bars.value))
const dateLabel = iso => new Date(iso).toLocaleString('zh-CN', {
  month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
})
const { active, feed, hint, watchRow, cancel } = useLive(row => {
  chosen.value = row
  refresh()
}, warn)
const busy = computed(() => !!active.value || saving.value)
const current = computed(() => active.value || chosen.value)
const editor = computed(() => !current.value)

function warn(err) {
  if (err.auth) access.value = true
  problem.value = err.message || '请求未完成，请检查后端服务'
}

async function initialize() {
  problem.value = ''
  try {
    if (password.value) sessionStorage.setItem('finsight.access', password.value)
    password.value = ''
    runtime.value = await request('runtime')
    access.value = false
    change(true)
  } catch (err) { warn(err) }
}
onMounted(initialize)

let version = 0
async function refresh(restore = false) {
  const id = ++version
  try {
    const data = await request('analysis/history?stockCode=' + code.value + '&pageSize=100')
    if (id !== version) return
    history.value = data.list
    if (restore && !busy.value && !question.value && !current.value) {
      const row = data.list.find(item => item.status === 'RUNNING') || data.list[0]
      if (row && row.status !== 'CREATED') open(row)
    }
  } catch (err) { if (id === version) warn(err) }
}

async function change(restore = false) {
  if (busy.value) return
  if (!valid(draft.value)) return warn(Error('请输入 0、3 或 6 开头的六位股票代码'))
  code.value = draft.value
  localStorage.setItem('finsight.stock', code.value)
  const stock = code.value
  chosen.value = null
  problem.value = question.value = ''
  preview.value = null
  history.value = []
  refresh(restore)
  try {
    const value = await request('market/preview/' + stock)
    if (code.value === stock) preview.value = value
  } catch (err) {
    if (code.value === stock) {
      preview.value = {}
      warn(err)
    }
  }
}

function open(row) {
  if (busy.value) return
  problem.value = ''
  chosen.value = null
  if (['RUNNING', 'CREATED'].includes(row.status)) watchRow(row)
  else chosen.value = row
}

async function compose(text = question.value) {
  chosen.value = null
  question.value = text
  problem.value = ''
  await nextTick()
  box.value?.focus()
}

async function start() {
  if (busy.value || !editor.value) return
  saving.value = true
  problem.value = ''
  try {
    const payload = prepare(code.value, question.value, strategy.value, selected.value)
    const created = await request('analysis/initiate', 'POST', payload)
    const row = { id: created.meetingId, userQuery: payload.query, status: 'RUNNING',
      stockCode: code.value, createdAt: new Date().toISOString(), analysisMode: created.analysisMode }
    history.value.unshift(row)
    watchRow(row, created.ticket)
    question.value = ''
  } catch (err) { warn(err) }
  finally { saving.value = false }
}

async function erase() {
  if (busy.value || !confirm('将永久删除 ' + code.value + ' 的所有研究记录，确认继续？')) return
  saving.value = true
  try {
    await request('analysis/history/' + code.value, 'DELETE')
    chosen.value = null
    await refresh()
  } catch (err) { warn(err) }
  finally { saving.value = false }
}

async function verify() {
  const row = chosen.value
  try {
    row.verification = await request('analysis/verification/session/' + row.id + '/retry', 'POST')
    if (row.verification.status === 'PENDING') problem.value = '尚无足够的已收盘日线，请稍后再查。'
  } catch (err) { warn(err) }
}
</script>

<template>
  <header>
    <div class="frame line">
      <div class="brand">
        <svg width="34" height="34" viewBox="0 0 36 36" aria-hidden="true">
          <rect width="36" height="36" rx="10" fill="#0c594a"/>
          <path d="M8 27V9h21l-5 5H13v4h8l-5 5h-3v4Z" fill="#d2f8b6"/>
        </svg>
        FinSight <span>多智能体研究台</span>
      </div>
      <div v-if="runtime" class="signals">
        <span>{{ runtime.demo ? '离线演示' : '模型已配置' }}</span>
        <span>{{ runtime.market === 'live' ? '外部行情' : '模拟行情' }}</span>
        <span v-if="runtime.mcp">研报 MCP</span>
      </div>
    </div>
  </header>
  <div v-if="problem" class="frame alert line" role="alert">
    {{ problem }} <button @click="problem = ''">关闭</button>
  </div>
  <form v-if="access" class="gate" @submit.prevent="initialize">
    <h2>访问研究台</h2>
    <input type="password" v-model="password" required placeholder="输入本地访问凭证" autocomplete="current-password">
    <button class="primary">继续</button>
  </form>
  <main v-else-if="runtime" class="frame">
    <aside>
      <form class="lookup" @submit.prevent="change()">
        <label for="stock">沪深股票代码</label>
        <div><input id="stock" inputmode="numeric" v-model.trim="draft" maxlength="6" :disabled="busy">
          <button :disabled="busy">切换 ↗</button>
        </div>
      </form>
      <section class="quote">
        <div class="line">
          <b>{{ code }} {{ preview?.quote?.stockName }}</b>
          <span>{{ code[0] === '6' ? '沪市' : '深市' }} A 股</span>
        </div>
        <div class="price">{{ displayPrice }} <small>元</small></div>
        <svg v-if="bars.length" viewBox="0 0 300 80" preserveAspectRatio="none" role="img" aria-label="近期收盘价趋势">
          <defs><linearGradient id="shade" x2="0" y2="1">
            <stop stop-color="#bdffb4" stop-opacity=".35"/><stop offset="1" stop-color="#bdffb4" stop-opacity="0"/>
          </linearGradient></defs>
          <path d="M0 21H300M0 45H300M0 69H300" stroke="#ffffff35" stroke-dasharray="3 5"/>
          <polygon :points="'0,80 ' + points + ' 300,80'" fill="url(#shade)"/>
          <polyline :points="points" fill="none" stroke="#c5f7a6" stroke-width="2.4" stroke-linejoin="round"/>
        </svg>
        <div class="line"><span>{{ bars.length ? '近 ' + bars.length + ' 个交易日' : '暂无日线' }}</span>
          <span>{{ preview ? preview.quote?.date ?? '报价不可用' : '获取中…' }}</span>
        </div>
      </section>
      <section class="archive">
        <div class="line"><h3>研究记录</h3><button class="link" :disabled="busy" @click="refresh()">↻ 刷新</button></div>
        <p v-if="!history.length" class="empty">完成首次研究后，可在这里回看报告。</p>
        <div class="list">
          <button v-for="row in history" :key="row.id" :disabled="busy" :aria-current="current?.id === row.id" @click="open(row)">
            <span>{{ row.userQuery }}</span>
            <small>{{ dateLabel(row.createdAt) }} · {{ modes[row.analysisMode] }} · {{ states[row.status] }}</small>
          </button>
        </div>
        <button v-if="history.length" class="link wipe" :disabled="busy" @click="erase">清空该股记录</button>
      </section>
    </aside>
    <div class="surface">
      <div class="line title">
        <h1>{{ editor ? '发起研究' : '研究报告' }} <span>{{ code }}</span></h1>
        <button v-if="active" class="link" @click="cancel().catch(warn)">停止分析</button>
        <button v-else-if="!editor" class="primary" @click="compose()">＋ 新研究</button>
      </div>
      <Report v-if="current" :record="current" :key="current.id" :live="feed" :hint="hint" @error="warn" @verify="verify" />
      <template v-else>
        <form class="pad" @submit.prevent="start">
          <textarea v-model="question" ref="box" :disabled="busy" aria-label="研究问题" maxlength="1500"
            placeholder="输入你想研究的问题，或从下方选择示例…"
            @keydown.enter="e => { if ((e.ctrlKey || e.metaKey) && !e.isComposing && !e.repeat) { e.preventDefault(); start() } }"></textarea>
          <div class="controls">
            <select aria-label="研究策略" v-model="strategy" :disabled="busy" @change="selected = []">
              <option :value="3">动态选角</option><option :value="1">并行研究</option><option :value="2">多空辩论</option>
            </select>
            <details class="roles" v-if="strategy !== 2" @focusout="e => { if (!e.currentTarget.contains(e.relatedTarget)) e.currentTarget.open = false }">
              <summary>@ 指定角色{{ selected.length ? ' · ' + selected.length : '' }}</summary>
              <div><label v-for="role in available" :key="role"><input type="checkbox" v-model="selected" :value="role"> {{ people[role] }}</label></div>
            </details>
            <small>Ctrl / ⌘ + Enter</small>
            <button class="primary" :disabled="busy">{{ busy ? '连接中…' : '开始分析' }} <span>↑</span></button>
          </div>
        </form>
        <div class="line ideas">
          <h3>试试这些问题</h3>
          <button class="link" @click="batch = 3 - batch">⇄ 换一组</button>
        </div>
        <div class="topics">
          <button v-for="topic in topics" :key="topic[0]" :disabled="busy" @click="compose(topic[1 + batch])">
            <strong><svg viewBox="0 0 24 24" width="21" height="21" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round"><path :d="topic[1]"/></svg>{{ topic[0] }}<span>↗</span></strong>
            {{ topic[1 + batch] }}
          </button>
        </div>
      </template>
      <footer>仅供研究参考，不构成投资建议。{{ runtime.demo ? '当前为离线演示，分析文字由规则生成。' : '模型生成的结论需人工核对。' }}</footer>
    </div>
  </main>
  <button v-else class="primary gate" @click="initialize">连接研究台</button>
</template>
