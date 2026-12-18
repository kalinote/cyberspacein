export function parseAgentSseData(raw) {
    const text = String(raw ?? '').trim()
    if (!text) return { ok: false, error: 'empty', value: null }
    try {
        return { ok: true, error: null, value: JSON.parse(text) }
    } catch (e) {
        return { ok: false, error: e?.message || 'parse', value: null }
    }
}

export function normalizeTodosListFromPayload(x) {
    if (Array.isArray(x)) return x
    if (x && typeof x === 'object') {
        if (Array.isArray(x.todos)) return x.todos
        if (Array.isArray(x.items)) return x.items
        if (Array.isArray(x.data)) return x.data
    }
    return []
}

export function appendStreamDelta(items, delta, ts, nextId) {
    const d = String(delta ?? '')
    const last = items[items.length - 1]
    if (last && last.kind === 'assistant_stream' && last.streaming === true) {
        last.text = String(last.text ?? '') + d
        last.updatedTs = ts
        return { merged: true }
    }
    items.push({
        id: nextId(),
        sseType: 'stream',
        kind: 'assistant_stream',
        ts,
        updatedTs: ts,
        text: d,
        streaming: true,
        resuming: false,
    })
    return { merged: false }
}

export function appendReasoningStreamDelta(items, delta, ts, nextId) {
    const d = String(delta ?? '')
    const last = items[items.length - 1]
    if (last && last.kind === 'assistant_reasoning_stream' && last.streaming === true) {
        last.text = String(last.text ?? '') + d
        last.updatedTs = ts
        return { merged: true }
    }
    items.push({
        id: nextId(),
        sseType: 'reasoning_stream',
        kind: 'assistant_reasoning_stream',
        ts,
        updatedTs: ts,
        text: d,
        streaming: true,
        resuming: false,
    })
    return { merged: false }
}

function closeActiveStreamKind(items, kind, streamEndPayload, ts) {
    const resuming = Boolean(streamEndPayload && streamEndPayload.resuming)
    let closed = false
    for (let i = items.length - 1; i >= 0; i--) {
        const it = items[i]
        if (it && it.kind === kind && it.streaming === true) {
            it.streaming = false
            it.resuming = resuming
            it.streamEndTs = ts
            closed = true
            break
        }
    }
    return closed
}

export function closeStreamInTimeline(items, streamEndPayload, ts, nextId) {
    const closedReasoning = closeActiveStreamKind(
        items,
        'assistant_reasoning_stream',
        streamEndPayload,
        ts
    )
    const closedAnswer = closeActiveStreamKind(items, 'assistant_stream', streamEndPayload, ts)
    if (closedReasoning || closedAnswer) {
        return { closed: true, closedReasoning, closedAnswer }
    }
    items.push({
        id: nextId(),
        sseType: 'stream_end',
        kind: 'system',
        ts,
        systemSubtype: 'stream_end_orphan',
        message: '收到流结束信号，但未找到进行中的流式输出',
        payload: streamEndPayload ?? null,
    })
    return { closed: false, closedReasoning: false, closedAnswer: false }
}

export function stringifyJsonSafe(value, space = 2) {
    try {
        return JSON.stringify(value, null, space)
    } catch {
        return String(value)
    }
}

// 接缝可能位于同一段正文中间，也可能跨越一次审批的请求与决议。
export function prependAgentHistory(older, current) {
    const newerApprovals = new Set(current.filter(item => item.kind === 'approval_required')
        .map(item => item.payload?.approval_request_id).filter(Boolean))
    const batch = older.filter(item => item.kind !== 'approval_required'
        || !newerApprovals.has(item.payload?.approval_request_id))
    const last = batch.at(-1)
    const first = current[0]
    if (last?.kind === 'assistant_stream' && last.streaming && first?.kind === 'assistant_stream') {
        first.text = last.text + first.text
        batch.pop()
    } else if (last?.kind === 'assistant_stream' && first?.systemSubtype === 'stream_end_orphan') {
        closeStreamInTimeline(batch, first.payload, first.ts)
        return [...batch, ...current.slice(1)]
    }
    return [...batch, ...current]
}
