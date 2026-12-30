import MarkdownIt from 'markdown-it'

export const people = {
  RESEARCHER: '研究员', TECHNICAL_ANALYST: '技术分析师', SENTIMENT_ANALYST: '舆情分析师',
  PORTFOLIO_MANAGER: '投资经理', DEBATER_1: '看多方', DEBATER_2: '看空方', SUPERVISOR: '规划师',
}
export const available = Object.keys(people).slice(0, 4)
export const modes = { AUTO: '动态选角', PIPELINE: '并行研究', DEBATE: '多空辩论' }
export const states = {
  CREATED: '等待连接', RUNNING: '研究中', COMPLETED: '已完成', CANCELLED: '已取消', FAILED: '未完成',
}
export const sources = {
  fundamentals: '估值', quote: '报价', news: '公告', technical: '日线', reports: '研报',
}

export function prepare(stockCode, query, strategyId, selected = []) {
  if (!/^[036]\d{5}$/.test(stockCode)) throw Error('请输入 0、3 或 6 开头的六位沪深股票代码')
  const targetRoles = new Set(selected)
  for (const role of available) {
    const tag = '@' + people[role]
    if (query.includes(tag)) {
      targetRoles.add(role)
      query = query.replaceAll(tag, '')
    }
  }
  if (strategyId === 2 && targetRoles.size) throw Error('多空辩论需要全体参与，请移除指定角色')
  if (!query.trim() || query.length > 1500) throw Error('请输入 1 到 1500 字的研究问题')
  return { stockCode, strategyId, query: query.trim(), targetRoles: [...targetRoles] }
}

// 每条 SSE 消息属于一次研究。重复事件不处理，序号不连续时由调用方重新订阅。
export function applyEvent(progress, kind, data) {
  if (data.sequence <= progress.cursor) return
  if (data.sequence !== progress.cursor + 1) throw Error('缺少事件')
  progress.cursor = data.sequence
  if (!data.role) return
  const item = progress.notes[data.role] ??= { fullOutput: '', tools: {} }
  if (kind === 'agent-status' && data.status === 'RUNNING') item.fullOutput = ''
  if (data.contentOverride) item.fullOutput = data.content ?? ''
  else if (data.content) item.fullOutput += data.content
  if (data.toolCalls) item.tools[data.toolCalls.name] = data.toolCalls.status
  item.status = kind === 'agent-role-error' ? 'FAILED' : data.status ?? item.status
}

export function spark(bars) {
  const prices = bars.map(b => b.close)
  const bottom = Math.min(...prices)
  const range = Math.max(...prices) - bottom
  return prices.map((value, i) =>
    [300 * i / Math.max(1, prices.length - 1), range ? 69 - (value - bottom) * 62 / range : 38]
      .map(n => n.toFixed(1)).join(',')
  ).join(' ')
}

// 模型输出只渲染排版，禁用原始 HTML 和会向外部地址发起请求的媒体。
const markdown = new MarkdownIt({ html: false, breaks: true }).disable(['image', 'link', 'autolink'])
export const renderNote = text => markdown.render(text ?? '')

export async function request(path, method = 'GET', payload) {
  const headers = {}
  const token = sessionStorage.getItem('finsight.access')
  if (token) headers.Authorization = token
  if (payload) headers['Content-Type'] = 'application/json'
  const response = await fetch('/api/' + path, {
    method, headers, body: JSON.stringify(payload), signal: AbortSignal.timeout(30000),
  })
  if (response.status === 401) throw Object.assign(Error('请输入有效访问凭证'), { auth: true })
  const json = await response.json()
  if (!response.ok) throw Error(json.message || (typeof json.detail === 'string' && json.detail) || '服务请求失败')
  return json.data
}
