import { ref, onBeforeUnmount } from 'vue'
import { request, applyEvent } from './research.js'

const events = ['agent-status', 'agent-role-error', 'agent-message', 'session-cancelled', 'session-error', 'session-complete']

export function useLive(finished, fail) {
  const active = ref(null)
  const feed = ref(null)
  const hint = ref('')
  let channel, timer, generation = 0

  function detach() {
    generation++
    clearTimeout(timer)
    channel?.close()
    channel = null
    active.value = null
    feed.value = null
    hint.value = ''
  }
  onBeforeUnmount(detach)

  function settle(row) {
    detach()
    finished(row)
  }

  function watchRow(row, firstTicket) {
    detach()
    const stamp = generation
    const id = row.id
    active.value = row
    feed.value = { cursor: 0, notes: {} }
    let retries = 0
    hint.value = '正在连接研究任务'

    function retry(err) {
      if (generation !== stamp) return
      channel?.close()
      clearTimeout(timer)
      if (err?.auth || ++retries > 6) {
        detach()
        fail(err?.auth ? err : Error('连接中断。请刷新研究记录，选择该任务继续查看。'))
        return
      }
      hint.value = '连接中断，正在恢复…'
      timer = setTimeout(() => connect(), Math.min(500 * 2 ** retries, 8000))
    }

    async function connect(initial) {
      const after = feed.value.cursor
      try {
        let ticket = initial
        if (!ticket) {
          const state = await request('analysis/session/' + id + '/resume?after=' + after, 'POST')
          if (stamp !== generation) return
          if (!state.ticket) {
            if (state.status === 'CREATED') return retry()
            return settle(state)
          }
          ticket = state.ticket
        }
        const route = initial ? '?' : '/resume?after=' + after + '&'
        const socket = new EventSource('/api/analysis/stream/' + id + route + 'ticket=' + encodeURIComponent(ticket))
        channel = socket
        socket.onopen = () => { if (channel === socket) hint.value = '正在收集证据与观点' }
        socket.onerror = () => { if (channel === socket) retry() }
        for (const type of events) socket.addEventListener(type, async event => {
          if (channel !== socket) return
          try {
            applyEvent(feed.value, type, JSON.parse(event.data))
            retries = 0
            if (!type.startsWith('session-')) return
            socket.close()
            channel = null
            const saved = await request('analysis/session/' + id)
            if (stamp === generation) settle(saved)
          } catch (err) { retry(err) }
        })
      } catch (err) { retry(err) }
    }
    connect(firstTicket)
  }

  async function cancel() {
    const stamp = generation
    const row = await request('analysis/session/' + active.value.id + '/cancel', 'POST')
    if (stamp === generation) settle(row)
  }
  return { active, feed, hint, watchRow, cancel }
}
