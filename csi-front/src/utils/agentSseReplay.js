import { openAuthenticatedSse } from '@/utils/agentSseClient'

export const AGENT_SSE_REPLAY_EVENT_TYPES = [
    'user_message',
    'status',
    'todos',
    'result',
    'notification',
    'progress',
    'step',
    'task_submitted',
    'stream',
    'stream_end',
    'approval_required',
    'report',
]

/**
 * 通过临时鉴权连接拉取一页 SSE 回放（不含后续实时事件）。
 * @param {string} url
 * @param {{ expectedLimit: number, eventTypes?: string[], idleMs?: number }} options
 * @returns {Promise<{ events: Array<{ type: string, data: string, lastEventId: string }>, boundary?: object }>}
 */
export function fetchReplayBatch(url, { expectedLimit, eventTypes = AGENT_SSE_REPLAY_EVENT_TYPES, idleMs = 400 } = {}) {
    return new Promise((resolve, reject) => {
        /** @type {Array<{ type: string, data: string, lastEventId: string }>} */
        const events = []
        let finished = false
        let boundary
        /** @type {ReturnType<typeof setTimeout> | null} */
        let idleTimer = null
        const controller = new AbortController()
        const cursor = /[?&]before_seq=/.test(url)
        const allowedTypes = new Set(eventTypes)

        function finish() {
            if (finished) return
            finished = true
            if (idleTimer) clearTimeout(idleTimer)
            controller.abort()
            resolve({ events, boundary })
        }

        function scheduleIdleFinish() {
            if (idleTimer) clearTimeout(idleTimer)
            idleTimer = setTimeout(finish, idleMs)
        }

        // 建连期间只处理超时，收到响应后才用空闲间隔判断回放完成。
        idleTimer = setTimeout(() => {
            finished = true
            controller.abort()
            reject(new Error('加载历史事件超时，请重试'))
        }, 30000)
        openAuthenticatedSse(url, {
            signal: controller.signal,
            onOpen: cursor ? undefined : scheduleIdleFinish,
            onEvent: (event) => {
                if (event.type === 'access_revoked') {
                    finished = true
                    clearTimeout(idleTimer)
                    controller.abort()
                    reject(Object.assign(new Error('已失去历史事件访问权限'), { kind: 'forbidden' }))
                    return
                }
                if (event.type === 'resync') {
                    finished = true
                    clearTimeout(idleTimer)
                    controller.abort()
                    reject(new Error('历史事件超出队列容量，请重新加载'))
                    return
                }
                if (event.type === 'replay_end') {
                    boundary = JSON.parse(event.data)
                    finish()
                    return
                }
                if (finished || (event.type !== 'message' && !allowedTypes.has(event.type))) return
                if (events.length >= expectedLimit) return
                events.push(event)
                if (cursor) return
                scheduleIdleFinish()
                if (events.length >= expectedLimit) finish()
            },
        }).then(() => {
            if (!finished && cursor && !boundary) throw new Error('历史事件传输中断，请重新加载')
            finish()
        }).catch((error) => {
            if (finished && controller.signal.aborted) return
            finished = true
            if (idleTimer) clearTimeout(idleTimer)
            controller.abort()
            reject(error)
        })
    })
}
