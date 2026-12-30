<script setup>
import { computed, ref } from 'vue'
import { people, states, modes, sources, renderNote, request } from './research.js'

const props = defineProps({ record: Object, live: Object, hint: String })
const emit = defineEmits(['error', 'verify'])
const out = computed(() => props.record.outputs ?? {})
const parts = computed(() => Object.entries(props.live?.notes ?? out.value.agentOutputs ?? {})
  .filter(([role]) => !out.value.debateHistory?.length || !role.startsWith('DEBATER'))
  .sort(([a], [b]) => Number(b === 'PORTFOLIO_MANAGER') - Number(a === 'PORTFOLIO_MANAGER')))
const proof = computed(() => props.record.verification)
const messages = { MATCHED: '核验通过', PARTIAL: '证据不全', CONFLICT: '核验冲突' }
const calls = { calling: '调用中', done: '已获取', failed: '未获取' }
const exporting = ref(false)
async function download() {
  exporting.value = true
  try {
    const body = await request('analysis/report/' + props.record.id + '/markdown')
    const file = URL.createObjectURL(new Blob([body], { type: 'text/markdown;charset=utf-8' }))
    const link = document.createElement('a')
    link.href = file
    link.download = 'FinSight-' + props.record.stockCode + '-' + props.record.id.slice(0, 6) + '.md'
    link.click()
    setTimeout(() => URL.revokeObjectURL(file), 3000)
  } catch (err) { emit('error', err) }
  finally { exporting.value = false }
}
</script>

<template>
  <article>
    <div class="line">
      <span class="meta">{{ modes[record.analysisMode] }} · {{ live ? hint : states[record.status] }}
        <template v-if="out.demo"> · 离线演示</template>
        <template v-if="out.quality"> · {{ messages[out.quality] }}</template>
      </span>
      <button class="link" v-if="!live && parts.length" :disabled="exporting" @click="download">导出 Markdown ↓</button>
    </div>
    <h2>{{ record.userQuery }}</h2>
    <p class="alert" v-if="out.errorMessage">{{ out.errorMessage }}</p>
    <div v-if="proof" class="verify">
      观点验证 · {{ proof.start }} 参考价 {{ proof.price }} 元 · {{ proof.direction === 'UP' ? '看涨' : '看跌' }}
      <button class="link" v-if="proof.status === 'PENDING'" @click="emit('verify')">等待第 {{ proof.horizon }} 根日线 · 重新检查</button>
      <span v-else>{{ proof.endDate }} 收盘 {{ proof.close }} 元，变化 {{ proof.referenceReturnPct }}%，方向{{ proof.matched ? '一致' : '不一致' }}</span>
    </div>
    <section v-for="[role,item] in parts" :key="role" class="note" :class="{ lead: role === 'PORTFOLIO_MANAGER' }">
      <strong>{{ people[role] || role }}</strong>
      <small v-if="live"> {{ states[item.status] }}</small>
      <small v-for="(status,name) in item.tools" :key="name"> · {{ sources[name] }}{{ calls[status] }}</small>
      <p v-if="live" class="raw">{{ item.fullOutput }}</p>
      <div class="prose" v-else v-html="renderNote(item.fullOutput)"></div>
    </section>
    <section v-if="out.debateHistory?.length">
      <h3>辩论轮次</h3>
      <div class="round" v-for="(round,i) in out.debateHistory" :key="i">
        <div v-for="(text,role) in round" :key="role">
          <b>第 {{ i + 1 }} 轮 · {{ people[role] }}</b>
          <div class="prose" v-html="renderNote(text)"></div>
        </div>
      </div>
    </section>
    <details v-if="out.evidence">
      <summary>工具证据 · {{ Object.keys(out.evidence).length }} 项</summary>
      <p v-if="out.missingTools?.length">未获取 {{ out.missingTools.join('、') }}</p>
      <details v-for="(value,key) in out.evidence" :key="key">
        <summary>{{ sources[key] || key }} · {{ value?.source || key }}</summary>
        <pre>{{ JSON.stringify(value, null, 2) }}</pre>
      </details>
    </details>
    <details v-if="out.usage">
      <summary>调用明细 · 模型 {{ out.usage.modelCalls }} 次 · 工具 {{ out.usage.toolCalls }} 次 · 历史记忆 {{ out.memoryUsed ?? 0 }} 条</summary>
      <p>{{ out.usage.simulated ? '模拟用量' : 'Token' }} {{ out.usage.tokens }} · 预估费用 {{ out.usage.cost ?? '未知' }}</p>
      <p v-for="(call,i) in out.usage.traces" :key="i">{{ people[call.role] || call.role }} · {{ call.model }} · {{ call.status }} {{ call.error }}</p>
    </details>
  </article>
</template>
