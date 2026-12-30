import { test } from 'node:test'
import assert from 'node:assert/strict'
import { prepare, applyEvent, spark, renderNote } from '../src/research.js'
import { topics } from '../src/ideas.js'

test('换题保留六个主题，十二个问题均能生成请求', () => {
  const questions = topics.flatMap(row => row.slice(2))
  assert.equal(new Set(questions).size, 12)
  for (const question of questions) {
    assert.ok(question.length > 24)
    assert.equal(prepare('000001', question, 3).query, question)
  }
})

test('拒绝非法标的、空问题和超长输入', () => {
  for (const ticker of ['123456', '60051', '../600519', '3000.0']) {
    assert.throws(() => prepare(ticker, '风险', 1))
  }
  assert.throws(() => prepare('600519', '@研究员 ', 1))
  assert.throws(() => prepare('600519', '涨'.repeat(1501), 3))
})

test('指定角色和文本提及合并去重', () => {
  const body = prepare('300750', '@研究员 @技术分析师 走势', 3, ['RESEARCHER'])
  assert.deepEqual(body.targetRoles, ['RESEARCHER', 'TECHNICAL_ANALYST'])
  assert.equal(body.query, '走势')
})

test('辩论只能使用完整阵容', () => {
  assert.throws(() => prepare('600519', '@研究员 分析', 2))
  assert.throws(() => prepare('600519', '分析', 2, ['RESEARCHER']))
  assert.deepEqual(prepare('600519', '分析', 2).targetRoles, [])
})

test('补发事件去重，缺段不会错误推进游标', () => {
  const progress = { cursor: 4, notes: {} }
  const send = sequence => applyEvent(progress, 'agent-message', { sequence, role: 'RESEARCHER', content: '一' })
  send(5)
  send(5)
  assert.throws(() => send(7))
  assert.equal(progress.cursor, 5)
  assert.equal(progress.notes.RESEARCHER.fullOutput, '一')
})

test('并行流与工具状态隔离，终稿覆盖草稿', () => {
  const progress = { cursor: 0, notes: {} }
  const send = (role, data) => applyEvent(progress, 'agent-message', { sequence: progress.cursor + 1, role, ...data })
  send('a', { content: '草稿' })
  send('b', { content: '独立' })
  send('a', { toolCalls: { name: 'quote', status: 'done' } })
  send('a', { content: '终稿', contentOverride: true })
  assert.equal(progress.notes.a.fullOutput, '终稿')
  assert.equal(progress.notes.a.tools.quote, 'done')
  assert.equal(progress.notes.b.fullOutput, '独立')
})

test('下一轮辩论清除前一轮文本，失败状态独立展示', () => {
  const progress = { cursor: 0, notes: {} }
  applyEvent(progress, 'agent-message', { sequence: 1, role: 'b', content: '第一轮' })
  applyEvent(progress, 'agent-status', { sequence: 2, role: 'b', status: 'RUNNING' })
  applyEvent(progress, 'agent-role-error', { sequence: 3, role: 'b', content: '中断' })
  assert.equal(progress.notes.b.fullOutput, '中断')
  assert.equal(progress.notes.b.status, 'FAILED')
})

test('平盘、单根日线和空序列安全绘图', () => {
  assert.equal(spark([]), '')
  for (const points of [[5], [3, 3], [9, 4, 10]]) {
    const line = spark(points.map(close => ({ close })))
    assert.doesNotMatch(line, /Infinity|NaN/)
    assert.equal(line.split(' ').length, points.length)
  }
})

test('模型输出允许强调语法，拦截 HTML 和远程图片', () => {
  const html = renderNote('**重点** <script>alert(1)</script> ![x](https://example.org/test)')
  assert.match(html, /<strong>重点/)
  assert.doesNotMatch(html, /<script|<img|<a /)
})
