<template>
  <el-dialog
    v-model="visible"
    :title="dialogTitle"
    width="min(96vw, 1200px)"
    top="4vh"
    destroy-on-close
    class="wiki-revision-preview-dialog wiki-revision-modal"
    :fullscreen="isMobile"
    modal-class="wiki-revision-overlay"
    @open="onOpen"
    @closed="onClosed"
  >
    <div v-if="detail" class="rounded-lg border border-amber-200 bg-amber-50/80 px-4 py-3 mb-4 text-sm text-amber-900">
      <p class="m-0 font-medium">正在查看历史版本（只读）</p>
      <p class="m-0 mt-1 text-xs text-amber-800/90">
        修订 {{ detail.revision }} · {{ getWikiChangeTypeLabel(detail.changeType) }}
        · {{ formatTime(detail.createdAt) }}
        <span v-if="detail.changeSummary"> · {{ detail.changeSummary }}</span>
        <span v-if="detail.restoredFromRevision != null">
          · 自第 {{ detail.restoredFromRevision }} 版恢复
        </span>
      </p>
    </div>

    <div v-loading="loading" element-loading-text="加载历史版本..." class="min-h-60 max-h-[65vh] overflow-y-auto pr-1">
      <div v-if="loadError" role="alert"><p>{{ loadError }}</p><el-button @click="loadRevision">重新加载</el-button></div>
      <template v-if="detail && !loading">
        <div class="mb-6">
          <h2 class="text-2xl font-bold text-gray-900 m-0">{{ detail.snapshot.title }}</h2>
          <div class="flex flex-wrap gap-2 mt-2">
            <el-tag v-if="detail.snapshot.status" size="small" type="info">
              {{ statusLabel(detail.snapshot.status) }}
            </el-tag>
            <el-tag
              v-for="cat in (detail.snapshot.categories || []).slice(0, 6)"
              :key="cat"
              size="small"
              type="info"
            >
              {{ cat }}
            </el-tag>
          </div>
          <p v-if="detail.snapshot.sourceNote" class="text-sm text-gray-500 mt-2 m-0">
            {{ detail.snapshot.sourceNote }}
          </p>
        </div>
        <RelatedFiles v-if="files.length" compact label="此修订的文件" :items="files" />
        <WikiSnapshotArticle :page="detail.snapshot" />
      </template>
    </div>

    <template #footer>
      <el-button @click="visible = false">关闭</el-button>
      <el-tooltip
        :content="isCurrentRevision ? '该版本已是当前页面内容' : ''"
        :disabled="!isCurrentRevision"
      >
        <span>
          <el-button
            type="primary"
            :disabled="!allowRestore || !detail || isCurrentRevision || loading"
            @click="handleRestore"
          >
            恢复到此版本
          </el-button>
        </span>
      </el-tooltip>
    </template>
  </el-dialog>
</template>

<script setup>
import RelatedFiles from '@/components/files/RelatedFiles.vue'
import { useManagedFiles } from '@/composables/useManagedFiles'
import { computed, provide, ref, watch } from 'vue'
import { ElMessageBox } from 'element-plus'
import WikiSnapshotArticle from '@/components/wiki/WikiSnapshotArticle.vue'
import { wikiApi } from '@/api/wiki.js'
import { formatDateTime } from '@/utils/action'
import { getWikiChangeTypeLabel } from '@/utils/wikiRevisionLabels.js'
import { useMobileViewport } from '@/composables/useMobileViewport'
import './wikiMobileDialogs.css'

const { isMobile } = useMobileViewport()
const loadError = ref('')
let requestGeneration = 0

/** @typedef {import('@/types/wiki.js').WikiRevisionDetail} WikiRevisionDetail */

const props = defineProps({
  allowRestore: { type: Boolean, default: true },
  modelValue: {
    type: Boolean,
    default: false,
  },
  wikiId: {
    type: String,
    default: '',
  },
  revision: {
    type: Number,
    default: 0,
  },
  currentRevision: {
    type: Number,
    default: 0,
  },
})

const emit = defineEmits(['update:modelValue', 'restore'])

const visible = ref(props.modelValue)
const loading = ref(false)
/** @type {import('vue').Ref<WikiRevisionDetail|null>} */
const detail = ref(null)
const record = computed(() => detail.value && visible.value ? { id: props.wikiId, revision: detail.value.revision } : null)
const { items: files, mapping } = useManagedFiles('wiki', record, { history: true })
provide('wikiFileView', { record, mapping })

/** @type {Record<string, string>} */
const STATUS_LABELS = {
  draft: '草稿',
  building: '构建中',
  published: '已发布',
}

watch(
  () => props.modelValue,
  (val) => {
    visible.value = val
  }
)

watch(visible, (val) => {
  emit('update:modelValue', val)
})

watch(
  () => props.revision,
  () => {
    if (visible.value && props.revision) {
      loadRevision()
    }
  }
)

const dialogTitle = computed(() =>
  props.revision ? `历史版本 · 修订 ${props.revision}` : '历史版本'
)

const isCurrentRevision = computed(
  () => detail.value != null && detail.value.revision === props.currentRevision
)

function onOpen() {
  loadRevision()
}

function onClosed() {
  requestGeneration += 1
  detail.value = null
}

/**
 * @param {string} [status]
 */
function statusLabel(status) {
  return (status && STATUS_LABELS[status]) || status || ''
}

/**
 * @param {string} raw
 */
function formatTime(raw) {
  if (!raw) return '—'
  return formatDateTime(raw, { includeSecond: true }) || raw
}

async function loadRevision() {
  if (!props.wikiId || !props.revision) return
  const generation = ++requestGeneration
  loading.value = true
  loadError.value = ''
  detail.value = null
  try {
    const response = await wikiApi.getRevision(props.wikiId, props.revision)
    if (generation !== requestGeneration) return
    detail.value = response
  } catch (error) {
    if (generation !== requestGeneration) return
    loadError.value = error?.message || '历史版本加载失败，请重试'
  } finally {
    if (generation === requestGeneration) loading.value = false
  }
}

async function handleRestore() {
  if (!props.allowRestore || !detail.value || isCurrentRevision.value) return
  const rev = detail.value.revision
  try {
    await ElMessageBox.confirm(
      `确定将当前页面恢复为修订 ${rev} 的内容？此操作不可撤销，并会产生新的修订号。`,
      '恢复到此版本',
      {
        type: 'warning',
        confirmButtonText: '恢复',
        cancelButtonText: '取消',
      }
    )
  } catch {
    return
  }
  if (props.allowRestore) emit('restore', rev)
}
</script>
