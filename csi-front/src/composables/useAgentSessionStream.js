import { computed, nextTick, onUnmounted, ref, toValue, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { agentApi } from '@/api/agent'
import {
    prependAgentHistory,
    appendStreamDelta,
    closeStreamInTimeline,
    parseAgentSseData,
    stringifyJsonSafe,
} from '@/utils/agentSse'
import { getAuthState } from '@/stores/auth'
import { safeMode } from '@/stores/safeMode'
import { analysisRequest } from '@/utils/agent/investigation'
import { hasPerm } from '@/utils/permissionKit'
import { PERM } from '@/utils/permissions'
import { getApprovalSourceLabel, isApprovalAwaitingUserAction } from '@/utils/agentApproval'
import { TODO_ITEM_STATUS } from '@/utils/action'
import { AgentSseError, openAuthenticatedSse } from '@/utils/agentSseClient'
import { fetchReplayBatch } from '@/utils/agentSseReplay'
import {
    getAgentSessionStatusLabel,
    getAgentSessionStatusTagType,
    isAgentSessionTerminalStatus,
} from '@/utils/agent/sessionStatus'

const DEFAULT_REPLAY_PAGE_SIZE = 20
const AGENT_SSE_TIMELINE_EVENT_TYPES = new Set([
    'notification',
    'progress',
    'step',
    'task_submitted',
    'report',
    'stream',
    'stream_end',
])

/**
 * @param {object} options
 * @param {import('vue').MaybeRefOrGetter<string>} options.sessionId
 * @param {import('vue').MaybeRefOrGetter<string>} [options.agentId]
 * @param {import('vue').MaybeRefOrGetter<string>} [options.agentIdFallback]
 * @param {import('vue').MaybeRefOrGetter<string>} [options.entityUuid]
 * @param {import('vue').MaybeRefOrGetter<string>} [options.entityType]
 * @param {import('vue').MaybeRefOrGetter<string|object>} [options.injectionParam]
 * @param {number} [options.replayPageSize]
 */
export function useAgentSessionStream(options = {}) {
    const session = ref(null)
    const sessionRuntimeStatus = ref('unknown')
    const sseConnected = ref(false)
    const sseError = ref('')

    const userPrompt = ref('')
    const sendLoading = ref(false)
    const cancelLoading = ref(false)
    const autoApprove = ref(false)
    let submission
    let throughSeq = null
    let firstSeq = null
    let lastConfirmed = 0
    let cursorMode = false
    let catchUpTo = 0

    const todos = ref([])
    const timelineItems = ref([])

    const replayPageSize = Number(options.replayPageSize) > 0 ? Number(options.replayPageSize) : DEFAULT_REPLAY_PAGE_SIZE
    const historyOffset = ref(0)
    const hasMoreHistory = ref(true)
    const historyLoading = ref(false)
    const replayReadyForPagination = ref(false)

    let timelineSeq = 0
    function nextTimelineId() {
        timelineSeq += 1
        return timelineSeq
    }

    /** @type {AbortController | null} */
    let streamAbortController = null
    /** @type {ReturnType<typeof setTimeout> | null} */
    let retryTimer = null
    let connectionGeneration = 0
    let retryCount = 0
    const maxRetries = 3

    let initialReplayPending = false
    let initialReplayCount = 0
    /** @type {ReturnType<typeof setTimeout> | null} */
    let initialReplayIdleTimer = null
    /** @type {ReturnType<typeof setTimeout> | null} */
    let loadOlderDebounceTimer = null

    const showApprovalDialog = ref(false)
    const pendingApproval = ref(null)
    const approvalReason = ref('')
    const showRejectReason = ref(false)
    const approvalLoading = ref(false)

    const eventsScrollEl = ref(null)
    const isEventsScrollAtBottom = ref(true)
    /** @type {ResizeObserver | null} */
    let eventsScrollResizeObserver = null

    const sessionId = computed(() => String(toValue(options.sessionId) || ''))
    const resolvedAgentId = computed(() => {
        const fromSession = session.value?.agent_id
        if (fromSession) return String(fromSession)
        const direct = toValue(options.agentId)
        if (direct) return String(direct)
        const fallback = toValue(options.agentIdFallback)
        return fallback ? String(fallback) : ''
    })
    const entityUuid = computed(() => String(toValue(options.entityUuid) || ''))
    const entityType = computed(() => String(toValue(options.entityType) || ''))

    const approvalDialogTitle = computed(() => {
        const label = getApprovalSourceLabel(pendingApproval.value?.source)
        return `审批请求 · ${label}`
    })

    function pushSystemTimeline(systemSubtype, message, payload = null) {
        const ts = new Date().toISOString()
        let metaJson = null
        if (payload != null && typeof payload === 'object') {
            try {
                metaJson = stringifyJsonSafe(payload, 2)
            } catch {
                metaJson = null
            }
        } else if (payload != null) {
            metaJson = String(payload)
        }
        timelineItems.value.push({
            id: nextTimelineId(),
            sseType: 'system',
            kind: 'system',
            ts,
            systemSubtype,
            message,
            metaJson,
        })
    }

    function pushParseErrorTimeline(sseType, raw, error, ts, ingestOpts = {}) {
        const items = ingestOpts.targetItems ?? timelineItems.value
        const idFn = ingestOpts.nextIdFn ?? nextTimelineId
        items.push({
            id: idFn(),
            sseType,
            kind: 'parse_error',
            ts,
            error: error || 'parse',
            rawSnippet: String(raw ?? '').slice(0, 4000),
        })
    }

    function pushParsedTimeline(sseType, ts, payload, ingestOpts = {}) {
        const items = ingestOpts.targetItems ?? timelineItems.value
        const idFn = ingestOpts.nextIdFn ?? nextTimelineId
        items.push({
            id: idFn(),
            sseType,
            kind: sseType,
            ts,
            payload,
        })
    }

    function findTimelineApprovalIndexInItems(items, requestId) {
        const id = requestId != null ? String(requestId) : ''
        if (!id) return -1
        for (let i = items.length - 1; i >= 0; i--) {
            const it = items[i]
            if (it?.kind === 'approval_required' && it.payload?.approval_request_id === id) {
                return i
            }
        }
        return -1
    }

    function onApprovalDialogClosed() {
        if (!showApprovalDialog.value) pendingApproval.value = null
    }

    function closeApprovalDialog() {
        showRejectReason.value = false
        approvalReason.value = ''
        showApprovalDialog.value = false
    }

    function clearApprovalDialogState() {
        showRejectReason.value = false
        approvalReason.value = ''
        pendingApproval.value = null
        showApprovalDialog.value = false
    }

    function handleApprovalRequiredEvent(raw) {
        noteInitialReplayEvent()
        const ts = new Date().toISOString()
        const p = parseAgentSseData(raw)
        if (!p.ok) {
            pushParseErrorTimeline('approval_required', raw, p.error, ts)
            return
        }
        const envelope = p.value
        const requestId = envelope?.approval_request_id

        const idx = findTimelineApprovalIndexInItems(timelineItems.value, requestId)
        if (isApprovalAwaitingUserAction(envelope)) {
            if (idx >= 0 && !isApprovalAwaitingUserAction(timelineItems.value[idx].payload)) return
            if (idx < 0) pushParsedTimeline('approval_required', ts, envelope)
            if (pendingApproval.value?.approval_request_id !== requestId) {
                clearApprovalDialogState()
                pendingApproval.value = envelope
            }
            revealPendingApproval()
            return
        }
        if (idx >= 0) {
            timelineItems.value[idx].payload = envelope
        } else {
            pushParsedTimeline('approval_required', ts, envelope)
        }

        if (pendingApproval.value?.approval_request_id === requestId) {
            clearApprovalDialogState()
        }
    }

    function revealPendingApproval() {
        if (initialReplayPending || catchUpTo > lastConfirmed || !pendingApproval.value) return
        if (sessionRuntimeStatus.value !== 'awaiting_approval' && cursorMode) return
        const requestRun = pendingApproval.value.run_id
        if (requestRun && session.value?.active_run_id && requestRun !== session.value.active_run_id) return
        showApprovalDialog.value = true
    }

    function ingestSseNamedEvent(sseType, raw, ingestOpts = {}) {
        const items = ingestOpts.targetItems ?? timelineItems.value
        const idFn = ingestOpts.nextIdFn ?? nextTimelineId
        const ts = new Date().toISOString()
        if (sseType === 'debug_prompt' || sseType === 'reasoning_stream') return
        if (sseType === 'stream') {
            const p = parseAgentSseData(raw)
            if (!p.ok) {
                pushParseErrorTimeline('stream', raw, p.error, ts, ingestOpts)
                return
            }
            appendStreamDelta(items, p.value?.delta ?? '', ts, idFn)
            return
        }
        if (sseType === 'stream_end') {
            const p = parseAgentSseData(raw)
            const payload = p.ok && p.value && typeof p.value === 'object' ? p.value : {}
            closeStreamInTimeline(items, payload, ts, idFn)
            return
        }
        const p = parseAgentSseData(raw)
        if (!p.ok) {
            pushParseErrorTimeline(sseType, raw, p.error, ts, ingestOpts)
            return
        }
        pushParsedTimeline(sseType, ts, p.value, ingestOpts)
    }

    function ingestApprovalRequiredToItems(raw, ingestOpts = {}) {
        const items = ingestOpts.targetItems ?? timelineItems.value
        const ts = new Date().toISOString()
        const p = parseAgentSseData(raw)
        if (!p.ok) {
            pushParseErrorTimeline('approval_required', raw, p.error, ts, ingestOpts)
            return
        }
        const envelope = p.value
        const requestId = envelope?.approval_request_id
        const idx = findTimelineApprovalIndexInItems(items, requestId)
        if (idx >= 0) {
            items[idx].payload = envelope
        } else {
            pushParsedTimeline('approval_required', ts, envelope, ingestOpts)
        }
    }

    function ingestTodosToItems(raw, ingestOpts = {}) {
        const items = ingestOpts.targetItems ?? timelineItems.value
        const idFn = ingestOpts.nextIdFn ?? nextTimelineId
        const ts = new Date().toISOString()
        const p = parseAgentSseData(raw)
        if (!p.ok) {
            pushParseErrorTimeline('todos', raw, p.error, ts, ingestOpts)
            return
        }
        const list = normalizeTodosPayload(p.value)
        let completed = 0
        let inProgress = 0
        let waiting = 0
        for (const t of list) {
            const s = t?.status
            if (s === TODO_ITEM_STATUS.COMPLETED || s === 'completed') completed++
            else if (s === TODO_ITEM_STATUS.IN_PROGRESS || s === 'in_progress') inProgress++
            else waiting++
        }
        const total = list.length
        items.push({
            id: idFn(),
            sseType: 'todos',
            kind: 'todos',
            ts,
            payload: p.value,
            todoCount: total,
            todoPreview: `共 ${total} 项，已完成 ${completed} 项，正在进行 ${inProgress} 项，等待进行 ${waiting} 项`,
        })
    }

    function buildTimelineBatch(events) {
        const batchItems = []
        const ingestOpts = {
            targetItems: batchItems,
            nextIdFn: nextTimelineId,
        }
        for (const ev of events) {
            if (ev.type === 'todos') {
                ingestTodosToItems(ev.data, ingestOpts)
            } else if (ev.type === 'approval_required') {
                ingestApprovalRequiredToItems(ev.data, ingestOpts)
            } else {
                ingestSseNamedEvent(ev.type, ev.data, ingestOpts)
            }
        }
        return batchItems
    }

    async function prependTimelineBatch(batchItems) {
        if (!batchItems.length) return
        const el = eventsScrollEl.value
        const prevHeight = el?.scrollHeight ?? 0
        const prevTop = el?.scrollTop ?? 0
        timelineItems.value = prependAgentHistory(batchItems, timelineItems.value)
        await nextTick()
        if (el) {
            el.scrollTop = prevTop + el.scrollHeight - prevHeight
            updateEventsScrollState()
        }
    }

    function clearInitialReplayTracking() {
        initialReplayPending = false
        initialReplayCount = 0
        replayReadyForPagination.value = false
        if (initialReplayIdleTimer) {
            clearTimeout(initialReplayIdleTimer)
            initialReplayIdleTimer = null
        }
    }

    function finalizeInitialReplay(boundary) {
        if (!initialReplayPending) return
        initialReplayPending = false
        if (initialReplayIdleTimer) {
            clearTimeout(initialReplayIdleTimer)
            initialReplayIdleTimer = null
        }
        hasMoreHistory.value = boundary ? boundary.has_older : initialReplayCount >= replayPageSize
        revealPendingApproval()
        historyOffset.value = replayPageSize
        replayReadyForPagination.value = true
    }

    function scheduleInitialReplayFinalize() {
        if (initialReplayIdleTimer) clearTimeout(initialReplayIdleTimer)
        initialReplayIdleTimer = setTimeout(finalizeInitialReplay, 400)
    }

    function startInitialReplayTracking() {
        clearInitialReplayTracking()
        initialReplayPending = true
        initialReplayCount = 0
    }

    function noteInitialReplayEvent() {
        if (!initialReplayPending) return
        initialReplayCount += 1
        if (!cursorMode) scheduleInitialReplayFinalize()
    }

    async function loadOlderEvents() {
        if (!replayReadyForPagination.value || !hasMoreHistory.value || historyLoading.value) return
        if (!resolvedAgentId.value || !sessionId.value) return

        const requestedSession = sessionId.value
        const generation = connectionGeneration
        historyLoading.value = true
        try {
            const url = agentApi.getAgentStatusUrl(resolvedAgentId.value, sessionId.value, {
                limit: replayPageSize,
                ...(firstSeq && throughSeq != null
                    ? { cursor: true, beforeSeq: firstSeq, throughSeq }
                    : { offset: historyOffset.value }),
            })
            const { events, boundary } = await fetchReplayBatch(url, { expectedLimit: replayPageSize })
            if (generation !== connectionGeneration || requestedSession !== sessionId.value) return
            if (!events.length) {
                hasMoreHistory.value = false
                return
            }
            const batchItems = buildTimelineBatch(events)
            await prependTimelineBatch(batchItems)
            if (generation !== connectionGeneration || requestedSession !== sessionId.value) return
            historyOffset.value += replayPageSize
            if (boundary) {
                firstSeq = boundary.first_seq
                hasMoreHistory.value = boundary.has_older
            } else if (events.length < replayPageSize) {
                hasMoreHistory.value = false
            }
        } catch (error) {
            if (generation !== connectionGeneration || requestedSession !== sessionId.value) return
            if (['unauthorized', 'forbidden'].includes(error?.kind)) return revokeSession()
            ElMessage.error(error?.message || '加载历史事件失败')
        } finally {
            if (generation === connectionGeneration) historyLoading.value = false
        }
    }

    function normalizeTodosPayload(raw) {
        if (Array.isArray(raw)) return raw
        if (raw && typeof raw === 'object') {
            if (Array.isArray(raw.todos)) return raw.todos
            if (Array.isArray(raw.items)) return raw.items
            if (Array.isArray(raw.data)) return raw.data
        }
        return []
    }

    function updateEventsScrollState() {
        const el = eventsScrollEl.value
        if (!el) return
        isEventsScrollAtBottom.value = el.scrollTop + el.clientHeight >= el.scrollHeight - 50
    }

    function onEventsScroll() {
        updateEventsScrollState()
        if (!replayReadyForPagination.value) return
        const el = eventsScrollEl.value
        if (!el) return
        if (el.scrollTop < 80 && hasMoreHistory.value && !historyLoading.value) {
            if (loadOlderDebounceTimer) clearTimeout(loadOlderDebounceTimer)
            loadOlderDebounceTimer = setTimeout(() => {
                loadOlderEvents()
            }, 300)
        }
    }

    function teardownEventsScrollObserver() {
        if (eventsScrollResizeObserver) {
            eventsScrollResizeObserver.disconnect()
            eventsScrollResizeObserver = null
        }
    }

    /** @param {boolean} [force] */
    function scrollEventsToBottom(force = false) {
        // 补载历史时由 prependTimelineBatch 保持阅读位置，避免自动跟随到底部。
        if (historyLoading.value) return
        if (!force && !isEventsScrollAtBottom.value) return
        const el = eventsScrollEl.value
        if (!el) return
        el.scrollTop = el.scrollHeight
    }

    /** @param {HTMLElement | null} el */
    function registerEventsScrollEl(el) {
        teardownEventsScrollObserver()
        eventsScrollEl.value = el
        if (!el) return
        updateEventsScrollState()
        scrollEventsToBottom(true)
        const content = el.firstElementChild
        if (content) {
            eventsScrollResizeObserver = new ResizeObserver(() => {
                scrollEventsToBottom()
            })
            eventsScrollResizeObserver.observe(content)
        }
    }

    watch(
        () => timelineItems.value,
        () => {
            scrollEventsToBottom()
        },
        { deep: true, flush: 'post' }
    )

    onUnmounted(() => {
        teardownEventsScrollObserver()
        disconnectSSE()
    })

    const statusRaw = computed(() => {
        const runtime = String(sessionRuntimeStatus.value || 'unknown')
        const persisted = session.value?.status ? String(session.value.status) : ''
        if (isAgentSessionTerminalStatus(persisted) && runtime === 'running') {
            return persisted
        }
        if (runtime !== 'unknown') return runtime
        return persisted || 'unknown'
    })

    const statusLabel = computed(() => getAgentSessionStatusLabel(statusRaw.value))
    const statusTagType = computed(() => getAgentSessionStatusTagType(statusRaw.value))

    const canSendMessage = computed(
        () =>
            Boolean(resolvedAgentId.value) &&
            Boolean(sessionId.value) &&
            isAgentSessionTerminalStatus(statusRaw.value) &&
            hasPerm(PERM.operations.agent.agent.execute) &&
            (!session.value?.task_id || hasPerm(PERM.operations.agent.report.create)) &&
            userPrompt.value.trim().length > 0 &&
            !sendLoading.value
    )

    const canCancel = computed(
        () =>
            Boolean(resolvedAgentId.value) &&
            Boolean(sessionId.value) &&
            hasPerm(PERM.operations.agent.cancel.execute) &&
            Boolean(session.value?.active_run_id) &&
            ['queued', 'running', 'awaiting_approval', 'paused'].includes(statusRaw.value) &&
            !cancelLoading.value
    )

    const canResume = computed(() => statusRaw.value === 'paused' && session.value?.active_run_id
        && hasPerm(PERM.operations.agent.agent.execute) && !cancelLoading.value)

    function todoStatusIcon(s) {
        if (s === TODO_ITEM_STATUS.PENDING || s === 'pending') return 'mdi:circle-outline'
        if (s === TODO_ITEM_STATUS.IN_PROGRESS || s === 'in_progress') return 'mdi:progress-clock'
        if (s === TODO_ITEM_STATUS.COMPLETED || s === 'completed') return 'mdi:check-circle'
        return 'mdi:circle-outline'
    }

    function todoStatusIconColor(s) {
        if (s === TODO_ITEM_STATUS.PENDING || s === 'pending') return 'text-gray-400'
        if (s === TODO_ITEM_STATUS.IN_PROGRESS || s === 'in_progress') return 'text-amber-600'
        if (s === TODO_ITEM_STATUS.COMPLETED || s === 'completed') return 'text-green-600'
        return 'text-gray-400'
    }

    function applySessionRuntimeStatus(nextStatus, data = {}) {
        const s = String(nextStatus ?? '').trim()
        if (!s) return
        const runId = data.run_id
        if (runId && session.value?.active_run_id && runId !== session.value.active_run_id) return
        sessionRuntimeStatus.value = data.queued ? 'queued' : s
        const terminal = isAgentSessionTerminalStatus(s)
        session.value = {
            ...session.value, status: sessionRuntimeStatus.value,
            ...(runId ? { active_run_id: terminal ? null : runId, last_run_id: runId } : {}),
            ...(data.result ? { result: data.result } : {}),
        }
        if (terminal) clearApprovalDialogState()
        if (s === 'awaiting_approval') revealPendingApproval()
    }

    function applyStatusFromSsePayload(raw) {
        const text = String(raw ?? '').trim()
        if (!text) return
        try {
            const x = JSON.parse(text)
            if (typeof x === 'string') {
                applySessionRuntimeStatus(x)
            } else if (x && typeof x === 'object' && x.status != null) {
                applySessionRuntimeStatus(x.status, x)
            }
        } catch {
            applySessionRuntimeStatus(text)
        }
    }

    function onTodosSse(raw) {
        noteInitialReplayEvent()
        const ts = new Date().toISOString()
        applyTodosFromSsePayload(raw)
        const p = parseAgentSseData(raw)
        if (!p.ok) {
            pushParseErrorTimeline('todos', raw, p.error, ts)
            return
        }
        ingestTodosToItems(raw)
    }

    function applyTodosFromSsePayload(raw) {
        const text = String(raw ?? '').trim()
        if (!text) {
            todos.value = []
            return
        }
        try {
            const x = JSON.parse(text)
            todos.value = normalizeTodosPayload(x)
        } catch {
            todos.value = []
        }
    }

    async function loadSessionDetail() {
        if (!sessionId.value) throw new Error('缺少 session_id 参数')
        const requestedSession = sessionId.value
        const generation = connectionGeneration
        const res = await agentApi.getAgentSessionDetail(requestedSession)
        // 切换或离开会话后，旧详情不能覆盖当前会话。
        if (generation !== connectionGeneration || requestedSession !== sessionId.value) return false
        if (res?.code !== 0) {
            throw new Error(res?.message || '获取会话详情失败')
        }
        const raw = res?.data && typeof res.data === 'object' ? res.data : null
        session.value = raw
        if (raw?.status === 'awaiting_approval' && raw.pending_approval) {
            pendingApproval.value = raw.pending_approval
        } else if (raw?.status && raw.status !== 'awaiting_approval') {
            clearApprovalDialogState()
        }
        if (raw?.status) {
            sessionRuntimeStatus.value = String(raw.run_status || raw.status)
        }
        return true
    }

    function applySnapshot(data) {
        timelineItems.value = []
        clearApprovalDialogState()
        session.value = { ...session.value, active_run_id: null, result: data.result }
        lastConfirmed = Number(data.through_seq || 0)
        throughSeq = lastConfirmed
        firstSeq = null
        hasMoreHistory.value = false
        if (data.expired) pushSystemTimeline('snapshot', '历史片段已过期，已恢复最近一次会话状态')
        if (data.user_prompt) pushParsedTimeline('user_message', new Date().toISOString(), { content: data.user_prompt })
        todos.value = normalizeTodosPayload(data.todos)
        applySessionRuntimeStatus(data.status, data)
        if (data.pending_approval) handleApprovalRequiredEvent(JSON.stringify(data.pending_approval))
        if (data.result || data.error) pushParsedTimeline('result', new Date().toISOString(), data)
    }

    function revokeSession() {
        disconnectSSE()
        resetStreamState()
        sseError.value = '会话访问权限已失效'
    }

    async function runSseAttempt(url, generation) {
        const controller = new AbortController()
        streamAbortController = controller
        try {
            await openAuthenticatedSse(url, {
                signal: controller.signal,
                afterSeq: lastConfirmed,
                onOpen: (meta) => {
                    if (generation !== connectionGeneration || controller.signal.aborted) return
                    // 连接建立后再判断回放结束，避免将建连等待误判为空历史。
                    cursorMode = Boolean(meta?.cursor)
                    if (initialReplayPending && !cursorMode) scheduleInitialReplayFinalize()
                    sseConnected.value = true
                    sseError.value = ''
                    if (!cursorMode) retryCount = 0
                },
                onEvent: (event) => {
                    if (generation !== connectionGeneration || controller.signal.aborted) return
                    const type = event?.type || 'message'
                    const raw = event?.data ?? ''
                    if (type === 'access_revoked') return revokeSession()
                    if (type === 'resync') {
                        throw new AgentSseError('事件积压，正在重新同步', { kind: 'network', retryable: true })
                    }
                    if (type === 'snapshot') return applySnapshot(JSON.parse(raw))
                    if (type === 'replay_end') {
                        const boundary = JSON.parse(raw)
                        cursorMode = true
                        retryCount = 0
                        if (throughSeq == null) {
                            throughSeq = boundary.through_seq
                            firstSeq ??= boundary.first_seq
                            if (boundary.catching_up || (firstSeq && boundary.first_seq !== firstSeq)) {
                                boundary.has_older = firstSeq > 1
                            }
                        }
                        catchUpTo = boundary.catching_up ? boundary.through_seq : 0
                        if (!boundary.catching_up) lastConfirmed = Math.max(lastConfirmed, boundary.through_seq)
                        finalizeInitialReplay(boundary)
                        revealPendingApproval()
                        return
                    }
                    const seq = Number(event.lastEventId || 0)
                    if (seq && seq <= lastConfirmed) return
                    if (type === 'user_message') {
                        const message = parseAgentSseData(raw).value
                        if (message?.run_id && (!session.value?.active_run_id || !initialReplayPending)) {
                            session.value = { ...session.value, active_run_id: message.run_id, result: null }
                            clearApprovalDialogState()
                        }
                        noteInitialReplayEvent()
                        ingestSseNamedEvent(type, raw)
                    } else if (type === 'status') {
                        noteInitialReplayEvent()
                        ingestSseNamedEvent(type, raw)
                        applyStatusFromSsePayload(raw)
                    } else if (type === 'todos') {
                        onTodosSse(raw)
                    } else if (type === 'result') {
                        noteInitialReplayEvent()
                        ingestSseNamedEvent(type, raw)
                        applyStatusFromSsePayload(raw)
                    } else if (type === 'approval_required') {
                        handleApprovalRequiredEvent(raw)
                    } else if (type === 'message' || AGENT_SSE_TIMELINE_EVENT_TYPES.has(type)) {
                        noteInitialReplayEvent()
                        ingestSseNamedEvent(type, raw)
                    }
                    if (seq) {
                        firstSeq ??= seq
                        lastConfirmed = seq
                        if (catchUpTo && lastConfirmed >= catchUpTo) {
                            catchUpTo = 0
                            revealPendingApproval()
                        }
                    }
                },
            })
            if (generation !== connectionGeneration || controller.signal.aborted) return
            throw new AgentSseError('实时连接已中断', {
                kind: 'network',
                retryable: true,
            })
        } catch (error) {
            if (
                generation !== connectionGeneration ||
                controller.signal.aborted ||
                error?.name === 'AbortError'
            ) return

            sseConnected.value = false
            if (['unauthorized', 'forbidden'].includes(error?.kind)) return revokeSession()
            if (error?.retryable && retryCount < maxRetries) {
                retryCount++
                const delay = Math.min(1000 * Math.pow(2, retryCount - 1), 10000)
                if (!cursorMode) pushSystemTimeline('sse_retry', `第 ${retryCount} 次重连，${delay}ms 后执行`)
                retryTimer = setTimeout(() => {
                    retryTimer = null
                    if (
                        generation === connectionGeneration &&
                        sessionId.value &&
                        resolvedAgentId.value
                    ) {
                        void runSseAttempt(url, generation)
                    }
                }, delay)
                return
            }

            sseError.value = error?.retryable
                ? 'SSE 连接失败，请刷新页面重试'
                : error?.message || '创建 SSE 连接失败'
            pushSystemTimeline('sse_error', sseError.value)
            if (error?.kind !== 'unauthorized' && error?.kind !== 'forbidden') {
                ElMessage.error(sseError.value)
            }
        } finally {
            if (streamAbortController === controller) streamAbortController = null
        }
    }

    function connectSSE() {
        if (!resolvedAgentId.value) {
            sseError.value = '缺少 agent_id 参数'
            return
        }
        if (!sessionId.value) {
            sseError.value = ''
            return
        }

        disconnectSSE()
        const url = agentApi.getAgentStatusUrl(resolvedAgentId.value, sessionId.value, {
            limit: replayPageSize,
            offset: 0,
            cursor: true,
        })
        startInitialReplayTracking()
        void runSseAttempt(url, connectionGeneration)
    }

    function disconnectSSE() {
        connectionGeneration++
        retryCount = 0
        if (retryTimer) {
            clearTimeout(retryTimer)
            retryTimer = null
        }
        if (streamAbortController) {
            streamAbortController.abort()
            streamAbortController = null
        }
        clearInitialReplayTracking()
        sseConnected.value = false
    }

    function parseInjectionParam() {
        const raw = toValue(options.injectionParam)
        if (raw == null) return undefined
        if (typeof raw === 'object') return raw
        const text = String(raw).trim()
        if (!text) return undefined
        try {
            const obj = JSON.parse(text)
            return obj && typeof obj === 'object' ? obj : undefined
        } catch {
            return undefined
        }
    }

    function buildMessageInjectionParam() {
        const merged = { ...(parseInjectionParam() || {}) }
        if (entityUuid.value) merged.entity_uuid = entityUuid.value
        if (entityType.value) merged.entity_type = entityType.value
        return merged
    }

    async function sendMessage() {
        if (!canSendMessage.value) return
        const generation = connectionGeneration
        const trimmedPrompt = userPrompt.value.trim()
        if (!trimmedPrompt) return
        try {
            sendLoading.value = true
            const injectionParam = buildMessageInjectionParam()
            submission = analysisRequest({
                agent_id: resolvedAgentId.value,
                session_id: sessionId.value,
                user_prompt: trimmedPrompt,
                injection_param:
                    Object.keys(injectionParam).length > 0 ? injectionParam : {},
                auto_approve: autoApprove.value && hasPerm(PERM.operations.agent.autoApproval.execute),
            }, submission)
            const res = await agentApi.sendAgentMessage(submission.data)
            if (generation !== connectionGeneration) return
            if (res?.code !== 0) {
                ElMessage.error(res?.message || '发送失败')
                return
            }
            if (res.data?.run_id && session.value?.last_run_id !== res.data.run_id) {
                session.value = { ...session.value, status: 'queued', active_run_id: res.data.run_id, result: null }
                sessionRuntimeStatus.value = 'queued'
            }
            ElMessage.success(autoApprove.value && res.data?.approval_policy !== 'auto_all'
                ? '已提交续聊请求，本轮写入仍需审批' : '已提交续聊请求')
            autoApprove.value = false
            submission = null
            pushSystemTimeline('client_message', '已提交续聊消息', res?.data || {})
            userPrompt.value = ''
        } catch (e) {
            if (generation === connectionGeneration) ElMessage.error(e?.message || '发送失败，请稍后重试')
        } finally {
            if (generation === connectionGeneration) sendLoading.value = false
        }
    }

    async function cancel(action = 'cancel') {
        if (action === 'resume' ? !canResume.value : !canCancel.value || !['cancel', 'pause'].includes(action)) return
        if (action === 'pause' && statusRaw.value !== 'running') return
        const generation = connectionGeneration
        const ref = {
            agent_id: resolvedAgentId.value,
            session_id: sessionId.value,
            run_id: session.value.active_run_id,
        }
        try {
            cancelLoading.value = true
            const res = action === 'resume' ? await agentApi.resumeAgent(ref)
                : action === 'pause' ? await agentApi.pauseAgent(ref)
                : await agentApi.cancelAgent({ ...ref, reason: '用户取消' })
            if (generation !== connectionGeneration) return
            if (res?.code !== 0 || res.data?.cancelled === false) {
                ElMessage.error(res?.message || '运行状态已变化')
                await loadSessionDetail()
                return
            }
            ElMessage.success(res?.message || '操作已提交')
            await loadSessionDetail()
        } catch (e) {
            if (generation === connectionGeneration) ElMessage.error(e?.message || '操作失败，请稍后重试')
        } finally {
            if (generation === connectionGeneration) cancelLoading.value = false
        }
    }

    function cancelRejectFlow() {
        showRejectReason.value = false
        approvalReason.value = ''
    }

    async function submitApprovalDecision(action) {
        if (approvalLoading.value || !hasPerm(PERM.operations.agent.approval.execute)) return
        const generation = connectionGeneration
        const requestId = pendingApproval.value?.approval_request_id
        if (!requestId) return
        if (!sessionId.value) {
            ElMessage.warning('缺少 session_id，无法提交审批')
            return
        }
        try {
            approvalLoading.value = true
            const decision =
                action === 'approve'
                    ? { action: 'approve' }
                    : {
                          action: 'reject',
                          reason: approvalReason.value?.trim() || undefined,
                      }
            const res = await agentApi.approveAgent({
                agent_id: resolvedAgentId.value,
                session_id: sessionId.value,
                approval_request_id: requestId,
                decisions: [decision],
            })
            if (generation !== connectionGeneration || requestId !== pendingApproval.value?.approval_request_id) return
            if (res?.code !== 0) {
                ElMessage.error(res?.message || '审批提交失败')
                await reloadSession()
                return
            }
            ElMessage.success(res?.message || '审批已提交')
            pushSystemTimeline('client_approve', '审批已提交', { decision })
            closeApprovalDialog()
        } catch (e) {
            if (generation !== connectionGeneration) return
            if (e?.code) {
                try {
                    await reloadSession()
                } catch {
                    revokeSession()
                }
            } else ElMessage.error(e?.message || '审批提交失败，请稍后重试')
        } finally {
            if (generation === connectionGeneration) approvalLoading.value = false
        }
    }

    function resetStreamState() {
        lastConfirmed = 0
        firstSeq = null
        throughSeq = null
        catchUpTo = 0
        cursorMode = false
        session.value = null
        submission = null
        userPrompt.value = ''
        autoApprove.value = false
        cancelLoading.value = false
        sendLoading.value = false
        approvalLoading.value = false
        timelineItems.value = []
        timelineSeq = 0
        todos.value = []
        sessionRuntimeStatus.value = 'unknown'
        historyOffset.value = 0
        hasMoreHistory.value = true
        historyLoading.value = false
        clearInitialReplayTracking()
        if (loadOlderDebounceTimer) {
            clearTimeout(loadOlderDebounceTimer)
            loadOlderDebounceTimer = null
        }
        clearApprovalDialogState()
    }

    async function reloadSession({ loadDetail = true } = {}) {
        disconnectSSE()
        const generation = connectionGeneration
        resetStreamState()
        if (loadDetail && sessionId.value) {
            try {
                if (await loadSessionDetail() === false) return
            } catch (e) {
                throw e
            }
        }
        if (sessionId.value && resolvedAgentId.value) {
            await nextTick()
            if (generation === connectionGeneration) connectSSE()
        }
    }

    async function startStreamForSession({ loadDetail = false } = {}) {
        disconnectSSE()
        const generation = connectionGeneration
        resetStreamState()
        if (loadDetail && sessionId.value) {
            try {
                if (await loadSessionDetail() === false) return
            } catch {
                // 嵌入场景可仅依赖 SSE
            }
        }
        if (sessionId.value && resolvedAgentId.value) {
            await nextTick()
            if (generation === connectionGeneration) connectSSE()
        }
    }

    watch([safeMode, () => getAuthState().sessionId, () => getAuthState().authorizationVersion], () => {
        if (!sessionId.value || (!session.value && !streamAbortController)) return
        if (!getAuthState().accessToken || !hasPerm(PERM.operations.agent.session.read)) return revokeSession()
        reloadSession().catch(revokeSession)
    }, { flush: 'sync' })

    return {
        session,
        agentId: resolvedAgentId,
        sessionId,
        sessionRuntimeStatus,
        sseConnected,
        sseError,
        userPrompt,
        autoApprove,
        sendLoading,
        cancelLoading,
        todos,
        timelineItems,
        hasMoreHistory: computed(() => replayReadyForPagination.value && hasMoreHistory.value),
        historyLoading,
        loadOlderEvents,
        showApprovalDialog,
        pendingApproval,
        approvalReason,
        showRejectReason,
        approvalLoading,
        approvalDialogTitle,
        eventsScrollEl,
        registerEventsScrollEl,
        scrollEventsToBottom,
        onEventsScroll,
        statusRaw,
        statusLabel,
        statusTagType,
        canSendMessage,
        canCancel,
        canResume,
        todoStatusIcon,
        todoStatusIconColor,
        entityUuid,
        entityType,
        loadSessionDetail,
        connectSSE,
        disconnectSSE,
        sendMessage,
        cancel,
        cancelRejectFlow,
        submitApprovalDecision,
        onApprovalDialogClosed,
        closeApprovalDialog,
        clearApprovalDialogState,
        resetStreamState,
        reloadSession,
        startStreamForSession,
        pushSystemTimeline,
    }
}
