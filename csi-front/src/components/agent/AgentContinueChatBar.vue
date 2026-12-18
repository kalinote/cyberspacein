<template>
    <div class="agent-chat-bar shrink-0 border-t border-gray-100 p-3 space-y-2 bg-white">
        <div v-if="showStatus" class="flex flex-wrap items-center gap-1.5 text-xs">
            <el-tag v-if="sseConnected" type="success" size="small">已连接</el-tag>
            <el-tag v-else-if="hasSession" type="warning" size="small">未连接</el-tag>
            <el-tag v-if="statusLabel" :type="statusTagType" size="small">{{ statusLabel }}</el-tag>
        </div>
        <el-input
            :model-value="userPrompt"
            type="textarea"
            :autosize="{ minRows: compact ? 2 : 3, maxRows: compact ? 4 : 8 }"
            :placeholder="placeholder"
            :disabled="!hasSession || !canOperate"
            aria-label="续聊消息"
            resize="none"
            @update:model-value="emit('update:userPrompt', $event)"
            @keydown.ctrl.enter.prevent="canOperate && canSendMessage && emit('send')"
        />
        <div class="flex gap-2">
            <el-button
                type="primary"
                size="small"
                class="flex-1"
                :loading="sendLoading"
                :disabled="!canSendMessage || !canOperate"
                @click="canOperate && canSendMessage && emit('send')"
            >
                发送
            </el-button>
            <el-button v-if="canResume && canOperate" size="small" :loading="cancelLoading" @click="emit('cancel', 'resume')">
                恢复
            </el-button>
            <el-button v-else-if="canPause && canCancel && canStop" size="small" :loading="cancelLoading" @click="emit('cancel', 'pause')">
                暂停
            </el-button>
            <el-button
                type="warning"
                size="small"
                :loading="cancelLoading"
                :disabled="!canCancel || !canStop"
                @click="canStop && canCancel && emit('cancel')"
            >
                {{ isMobile ? '停止任务' : '取消' }}
            </el-button>
        </div>
    </div>
</template>

<script setup>
import { computed } from 'vue'
import { useMobileViewport } from '@/composables/useMobileViewport'
import { hasPerm } from '@/utils/permissionKit'
import { PERM } from '@/utils/permissions'

const { isMobile } = useMobileViewport()
const canOperate = computed(() => hasPerm(PERM.operations.agent.agent.execute))
const canStop = computed(() => hasPerm(PERM.operations.agent.cancel.execute))
defineProps({
    canPause: Boolean,
    canResume: Boolean,
    userPrompt: {
        type: String,
        default: '',
    },
    sendLoading: {
        type: Boolean,
        default: false,
    },
    cancelLoading: {
        type: Boolean,
        default: false,
    },
    canSendMessage: {
        type: Boolean,
        default: false,
    },
    canCancel: {
        type: Boolean,
        default: false,
    },
    hasSession: {
        type: Boolean,
        default: false,
    },
    sseConnected: {
        type: Boolean,
        default: false,
    },
    statusLabel: {
        type: String,
        default: '',
    },
    statusTagType: {
        type: String,
        default: 'info',
    },
    showStatus: {
        type: Boolean,
        default: true,
    },
    compact: {
        type: Boolean,
        default: true,
    },
    placeholder: {
        type: String,
        default: '继续提问或补充分析要求',
    },
})

const emit = defineEmits(['update:userPrompt', 'send', 'cancel'])
</script>

<style scoped>
@media (max-width: 767px) {
    .agent-chat-bar :deep(button) { min-height: 44px; }
    .agent-chat-bar :deep(textarea) { font-size: 16px; max-height: 26dvh; }
}
</style>
