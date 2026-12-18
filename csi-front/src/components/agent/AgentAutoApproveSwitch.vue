<template>
    <div v-if="hasPerm(PERM.operations.agent.autoApproval.execute)" class="flex items-center gap-2 shrink-0">
        <el-switch v-model="autoApprove" size="small" />
        <span class="text-sm text-gray-600 whitespace-nowrap">本轮自动执行</span>
        <el-tooltip
            content="仅限本轮已获授权且工作区允许的操作，其余变更仍需审批"
            placement="top"
        >
            <Icon icon="mdi:help-circle-outline" class="text-gray-400 text-base cursor-help" />
        </el-tooltip>
    </div>
</template>

<script setup>
import { Icon } from '@iconify/vue'
import { hasPerm } from '@/utils/permissionKit'
import { PERM } from '@/utils/permissions'

const autoApprove = defineModel({ type: Boolean, default: false })
</script>
