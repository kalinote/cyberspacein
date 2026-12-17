<template>
  <div class="min-h-screen bg-gray-50">
    <Header />
    <main v-if="isMobile" class="mobile-action-page">
      <div class="mobile-action-heading">
        <h1>行动记录</h1>
        <el-button :loading="loading" aria-label="刷新行动记录" @click="fetchActions()">刷新</el-button>
      </div>
      <p class="mobile-action-intro">跟进执行进度，处理异常并查看结果。</p>
      <div class="mobile-action-metrics">
        <div><span>执行中</span><strong>{{ statistics.running }}</strong></div>
        <div><span>失败</span><strong>{{ statistics.failed }}</strong></div>
        <div><span>部分完成</span><strong>{{ statistics.partiallyCompleted }}</strong></div>
      </div>
      <form class="mobile-action-toolbar" @submit.prevent="handleFilterChange">
        <el-input v-model="filters.keyword" placeholder="搜索行动名称或描述" aria-label="搜索行动" clearable @clear="handleFilterChange" />
        <el-button type="primary" native-type="submit">搜索</el-button>
        <el-select v-model="filters.status" aria-label="行动状态" placeholder="全部状态" clearable @change="handleFilterChange">
          <el-option v-for="status in Object.values(ACTION_STATUS)" :key="status" :value="status" :label="getStatusText(status)" />
        </el-select>
        <el-button @click="mobileDateVisible = true">{{ filters.dateRange ? '已选日期' : '日期筛选' }}</el-button>
      </form>
      <el-alert v-if="mobileHistoryError" :title="mobileHistoryError" type="error" :closable="false" show-icon class="mb-4" />
      <div v-loading="loading" class="mobile-action-list">
        <MobileActionCard v-for="action in actions" :key="action.id" :action="action" :busy="mobileBusyId === action.id" :disabled="Boolean(mobileBusyId || deletingId)"
          @view="viewActionDetail($event.id)" @operate="operateAction" :allow-delete="!deletingId" @delete="deleteAction(action.id)" />
        <el-empty v-if="!loading && !mobileHistoryError && !actions.length" description="暂无符合条件的行动" :image-size="72" />
      </div>
      <div v-if="pagination.total" class="mobile-action-pagination">
        <el-pagination v-model:current-page="pagination.page" :page-size="pagination.pageSize" :total="pagination.total" :pager-count="5" layout="prev, pager, next" @current-change="handlePageChange" />
      </div>
      <MobileSheet v-model="mobileDateVisible" title="行动创建日期">
        <el-form class="mobile-action-panel" label-position="top">
          <el-form-item label="开始日期"><el-input v-model="mobileDateFrom" type="date" aria-label="开始日期" /></el-form-item>
          <el-form-item label="结束日期"><el-input v-model="mobileDateTo" type="date" aria-label="结束日期" /></el-form-item>
        </el-form>
        <template #footer>
          <el-button @click="mobileDateFrom = ''; mobileDateTo = ''; filters.dateRange = null; mobileDateVisible = false; handleFilterChange()">清除</el-button>
          <el-button type="primary" :disabled="!mobileDateFrom || !mobileDateTo || mobileDateTo < mobileDateFrom"
            @click="filters.dateRange = [mobileDateFrom, mobileDateTo]; mobileDateVisible = false; handleFilterChange()">应用日期</el-button>
        </template>
      </MobileSheet>
    </main>
    <template v-else>
    
    <FunctionalPageHeader
      title-prefix="历史行动"
      title-suffix="记录"
      subtitle="查看所有已创建和已执行的行动历史记录"
    />

    <div class="max-w-480 mx-auto px-4 sm:px-6 lg:px-8 py-8">
      <!-- 筛选栏 -->
      <div class="bg-white rounded-2xl p-6 shadow-sm border border-gray-200 mb-6">
        <div class="grid grid-cols-1 md:grid-cols-4 gap-4">
          <div>
            <label class="block text-sm font-medium text-gray-700 mb-2">搜索行动</label>
            <el-input
              v-model="filters.keyword"
              placeholder="搜索行动名称或描述..."
              clearable
              @input="handleFilterChange"
            >
              <template #prefix>
                <Icon icon="mdi:magnify" class="text-gray-400" />
              </template>
            </el-input>
          </div>
          <div>
            <label class="block text-sm font-medium text-gray-700 mb-2">状态筛选</label>
            <el-select
              v-model="filters.status"
              placeholder="全部状态"
              clearable
              class="w-full"
              @change="handleFilterChange"
            >
              <el-option label="全部状态" value="" />
              <el-option label="未知" :value="ACTION_STATUS.UNKNOWN" />
              <el-option label="未就绪" :value="ACTION_STATUS.UNREADY" />
              <el-option label="已就绪" :value="ACTION_STATUS.READY" />
              <el-option label="执行中" :value="ACTION_STATUS.RUNNING" />
              <el-option label="已完成" :value="ACTION_STATUS.COMPLETED" />
              <el-option label="部分完成" :value="ACTION_STATUS.PARTIALLY_COMPLETED" />
              <el-option label="已暂停" :value="ACTION_STATUS.PAUSED" />
              <el-option label="已停止" :value="ACTION_STATUS.STOPPED" />
              <el-option label="失败" :value="ACTION_STATUS.FAILED" />
              <el-option label="已取消" :value="ACTION_STATUS.CANCELLED" />
              <el-option label="超时" :value="ACTION_STATUS.TIMEOUT" />
            </el-select>
          </div>
          <div>
            <label class="block text-sm font-medium text-gray-700 mb-2">时间范围</label>
            <el-date-picker
              v-model="filters.dateRange"
              type="daterange"
              range-separator="至"
              start-placeholder="开始日期"
              end-placeholder="结束日期"
              class="w-full"
              @change="handleFilterChange"
            />
          </div>
          <div class="flex items-end">
            <el-button type="primary" class="w-full" @click="handleFilterChange">
              <template #icon><Icon icon="mdi:filter" /></template>
              应用筛选
            </el-button>
          </div>
        </div>
      </div>

      <!-- 统计卡片 -->
      <div class="grid grid-cols-1 md:grid-cols-5 gap-6 mb-6">
        <div class="bg-white rounded-xl p-6 shadow-sm border border-blue-100">
          <div class="flex items-center justify-between">
            <div>
              <p class="text-sm text-gray-500 mb-1">总行动数</p>
              <p class="text-2xl font-bold text-gray-900">{{ statistics.total }}</p>
            </div>
            <div class="w-12 h-12 bg-blue-100 rounded-xl flex items-center justify-center">
              <Icon icon="mdi:file-document-multiple" class="text-blue-600 text-2xl" />
            </div>
          </div>
        </div>
        <div class="bg-white rounded-xl p-6 shadow-sm border border-green-100">
          <div class="flex items-center justify-between">
            <div>
              <p class="text-sm text-gray-500 mb-1">已完成</p>
              <p class="text-2xl font-bold text-gray-900">{{ statistics.completed }}</p>
            </div>
            <div class="w-12 h-12 bg-green-100 rounded-xl flex items-center justify-center">
              <Icon icon="mdi:check-circle" class="text-green-600 text-2xl" />
            </div>
          </div>
        </div>
        <div class="bg-white rounded-xl p-6 shadow-sm border border-amber-100">
          <div class="flex items-center justify-between">
            <div>
              <p class="text-sm text-gray-500 mb-1">执行中</p>
              <p class="text-2xl font-bold text-gray-900">{{ statistics.running }}</p>
            </div>
            <div class="w-12 h-12 bg-amber-100 rounded-xl flex items-center justify-center">
              <Icon icon="mdi:play-circle" class="text-amber-600 text-2xl" />
            </div>
          </div>
        </div>
        <div class="bg-white rounded-xl p-6 shadow-sm border border-violet-100">
          <div class="flex items-center justify-between">
            <div>
              <p class="text-sm text-gray-500 mb-1">部分完成</p>
              <p class="text-2xl font-bold text-gray-900">{{ statistics.partiallyCompleted }}</p>
            </div>
            <div class="w-12 h-12 bg-violet-100 rounded-xl flex items-center justify-center">
              <Icon icon="mdi:circle-slice-5" class="text-violet-600 text-2xl" />
            </div>
          </div>
        </div>
        <div class="bg-white rounded-xl p-6 shadow-sm border border-red-100">
          <div class="flex items-center justify-between">
            <div>
              <p class="text-sm text-gray-500 mb-1">失败</p>
              <p class="text-2xl font-bold text-gray-900">{{ statistics.failed }}</p>
            </div>
            <div class="w-12 h-12 bg-red-100 rounded-xl flex items-center justify-center">
              <Icon icon="mdi:alert-circle" class="text-red-600 text-2xl" />
            </div>
          </div>
        </div>
      </div>

      <!-- 行动列表 -->
      <div class="bg-white rounded-2xl shadow-sm border border-gray-200">
        <div class="p-6 border-b border-gray-200 flex items-center justify-between">
          <h2 class="text-lg font-bold text-gray-900">行动列表</h2>
          <div class="flex items-center gap-3">
            <el-button-group>
              <el-button :type="viewMode === 'card' ? 'primary' : ''" @click="viewMode = 'card'">
                <template #icon><Icon icon="mdi:view-grid" /></template>
                卡片视图
              </el-button>
              <el-button :type="viewMode === 'table' ? 'primary' : ''" @click="viewMode = 'table'">
                <template #icon><Icon icon="mdi:table" /></template>
                表格视图
              </el-button>
            </el-button-group>
          </div>
        </div>

        <div v-loading="loading" :element-loading-text="'加载中...'" class="min-h-100">
          <!-- 卡片视图 -->
          <div v-if="viewMode === 'card'" class="p-6">
            <div v-if="actions.length === 0" class="flex flex-col items-center justify-center py-16">
              <Icon icon="mdi:inbox" class="text-6xl text-gray-300 mb-4" />
              <p class="text-gray-500 text-lg mb-2">暂无行动记录</p>
              <p class="text-gray-400 text-sm">创建新行动后，历史记录将显示在这里</p>
            </div>

            <div v-else class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5 gap-6">
              <div
                v-for="action in actions"
                :key="action.id"
                class="flex min-w-0 flex-col bg-gray-50 rounded-xl p-6 border border-gray-200 hover:shadow-lg transition-all cursor-pointer"
                @click="viewActionDetail(action.id)"
              >
                <div class="flex shrink-0 items-start justify-between mb-2">
                  <div class="min-w-0 flex-1">
                    <h3 class="text-lg font-bold text-gray-900 line-clamp-1">{{ action.name }}</h3>
                  </div>
                  <div class="shrink-0 ml-2 flex items-center gap-1.5">
                    <el-tag
                      v-if="action.debug"
                      size="small"
                      effect="plain"
                      class="border-slate-300! text-slate-600! bg-slate-50!"
                    >
                      调试
                    </el-tag>
                    <el-tag
                      size="small"
                      effect="plain"
                      :class="SCHEDULING_MODE_TAG_CLASSES[action.schedulingMode]"
                    >
                      {{ action.schedulingMode === 'streaming' ? '异步执行' : '同步执行' }}
                    </el-tag>
                    <el-tag
                      :type="getStatusTagType(action.status)"
                      size="small"
                      class="border-0"
                    >
                      {{ getStatusText(action.status) }}
                    </el-tag>
                  </div>
                </div>

                <div class="flex-1 mb-4">
                  <p v-if="action.start_blocked_reason" class="text-sm text-amber-700 break-words">启动被拦截 · {{ action.start_blocked_reason }}</p>
                  <p class="text-sm text-gray-600 line-clamp-2 break-words">{{ action.description }}</p>
                </div>

                <div class="shrink-0 space-y-2 mb-4">
                  <div v-if="action.startTime" class="flex items-center justify-between text-sm">
                    <span class="text-gray-500 flex items-center gap-2">
                      <Icon icon="mdi:play-circle" class="text-green-500" />
                      开始时间
                    </span>
                    <span class="font-medium text-gray-900">{{ formatDateTime(action.startTime) }}</span>
                  </div>
                  <div v-if="action.endTime" class="flex items-center justify-between text-sm">
                    <span class="text-gray-500 flex items-center gap-2">
                      <Icon icon="mdi:stop-circle" class="text-red-500" />
                      结束时间
                    </span>
                    <span class="font-medium text-gray-900">{{ formatDateTime(action.endTime) }}</span>
                  </div>
                  <div v-if="action.duration" class="flex items-center justify-between text-sm">
                    <span class="text-gray-500 flex items-center gap-2">
                      <Icon icon="mdi:clock-outline" class="text-purple-500" />
                      执行时长
                    </span>
                    <span class="font-medium text-gray-900">{{ formatDuration(action.duration, 'milliseconds') }}</span>
                  </div>
                </div>

                <div
                  v-if="ACTION_PROGRESS_STATUSES.has(action.status)"
                  class="shrink-0 mb-4"
                >
                  <div class="flex justify-between text-xs text-gray-600 mb-1">
                    <span>执行进度</span>
                    <span v-if="action.totalSteps">
                      {{ action.completedSteps }}/{{ action.totalSteps }} 步骤
                    </span>
                  </div>
                  <div class="h-2 bg-gray-200 rounded-full overflow-hidden">
                    <div
                      class="h-full rounded-full transition-all"
                      :class="UNSUCCESSFUL_TERMINAL_STATUSES.has(action.status)
                        ? 'bg-linear-to-r from-red-500 to-yellow-400'
                        : 'bg-linear-to-r from-blue-500 to-cyan-400'"
                      :style="{ width: (action.progress || 0) + '%' }"
                    ></div>
                  </div>
                </div>

                <div class="flex shrink-0 items-center gap-2 pt-4 border-t border-gray-200">
                  <el-button type="primary" link size="small" class="flex-1" @click.stop="viewActionDetail(action.id)">
                    <template #icon><Icon icon="mdi:eye" /></template>
                    查看详情
                  </el-button>
                  <el-button
                    v-if="REPLAYABLE_ACTION_STATUSES.has(action.status)"
                    :type="RETRYABLE_ACTION_STATUSES.has(action.status) ? 'warning' : 'success'"
                    link
                    size="small"
                    :loading="retryingActionId === action.id"
                    @click.stop="replayAction(action)"
                  >
                    <template #icon>
                      <Icon :icon="RETRYABLE_ACTION_STATUSES.has(action.status) ? 'mdi:refresh' : 'mdi:replay'" />
                    </template>
                    {{ RETRYABLE_ACTION_STATUSES.has(action.status) ? '重试' : '重新执行' }}
                  </el-button>
                  <el-button
                    v-if="action.status === ACTION_STATUS.RUNNING"
                    type="warning"
                    link
                    size="small"
                    @click.stop="pauseAction(action.id)"
                  >
                    <template #icon><Icon icon="mdi:pause" /></template>
                    暂停
                  </el-button>
                  <el-button
                    v-if="action.status === ACTION_STATUS.PAUSED"
                    type="success"
                    link
                    size="small"
                    @click.stop="resumeAction(action.id)"
                  >
                    <template #icon><Icon icon="mdi:play" /></template>
                    恢复
                  </el-button>
                  <el-button
                    v-if="[ACTION_STATUS.RUNNING, ACTION_STATUS.PAUSED].includes(action.status) || (action.status === ACTION_STATUS.READY && action.start_blocked_reason)"
                    type="danger"
                    link
                    size="small"
                    @click.stop="stopAction(action.id)"
                  >
                    <template #icon><Icon icon="mdi:stop" /></template>
                    停止
                  </el-button>
                  <el-button v-if="hasPerm(PERM.operations.action.instance.delete) && deletableStatuses.has(action.status)" :loading="deletingId === action.id" type="danger" link size="small" @click.stop="deleteAction(action.id)">
                    <template #icon><Icon icon="mdi:delete" /></template>
                    删除
                  </el-button>
                </div>
              </div>
            </div>
          </div>

          <!-- 表格视图 -->
          <div v-else class="overflow-x-auto">
            <el-table :data="actions" stripe style="width: 100%">
              <el-table-column prop="name" label="行动名称" min-width="200">
                <template #default="{ row }">
                  <div class="flex items-center gap-2">
                    <div class="w-2 h-2 rounded-full" :class="getStatusDotClass(row.status)"></div>
                    <span class="font-medium">{{ row.name }}</span>
                    <el-tag
                      v-if="row.debug"
                      size="small"
                      effect="plain"
                      class="border-slate-300! text-slate-600! bg-slate-50!"
                    >
                      调试
                    </el-tag>
                    <el-tag
                      size="small"
                      effect="plain"
                      :class="SCHEDULING_MODE_TAG_CLASSES[row.schedulingMode]"
                    >
                      {{ row.schedulingMode === 'streaming' ? '异步执行' : '同步执行' }}
                    </el-tag>
                  </div>
                </template>
              </el-table-column>
              <el-table-column prop="description" label="描述" min-width="250" show-overflow-tooltip>
                <template #default="{ row }">
                  <span v-if="row.start_blocked_reason" class="text-amber-700">启动被拦截 · {{ row.start_blocked_reason }}</span>
                  <span v-else>{{ row.description }}</span>
                </template>
              </el-table-column>
              <el-table-column prop="status" label="状态" width="120">
                <template #default="{ row }">
                  <el-tag :type="getStatusTagType(row.status)" size="small" class="border-0">
                    {{ getStatusText(row.status) }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column prop="startTime" label="开始时间" width="180">
                <template #default="{ row }">
                  {{ row.startTime ? formatDateTime(row.startTime) : '-' }}
                </template>
              </el-table-column>
              <el-table-column prop="endTime" label="结束时间" width="180">
                <template #default="{ row }">
                  {{ row.endTime ? formatDateTime(row.endTime) : '-' }}
                </template>
              </el-table-column>
              <el-table-column prop="progress" label="进度" width="120">
                <template #default="{ row }">
                  <div v-if="ACTION_PROGRESS_STATUSES.has(row.status)" class="flex items-center gap-2">
                    <div class="flex-1 h-2 bg-gray-200 rounded-full overflow-hidden">
                      <div
                        class="h-full rounded-full"
                        :class="UNSUCCESSFUL_TERMINAL_STATUSES.has(row.status)
                          ? 'bg-linear-to-r from-red-500 to-yellow-400'
                          : 'bg-linear-to-r from-blue-500 to-cyan-400'"
                        :style="{ width: (row.progress || 0) + '%' }"
                      ></div>
                    </div>
                    <span class="text-xs text-gray-600 w-10 text-right">{{ row.progress || 0 }}%</span>
                  </div>
                  <span v-else class="text-gray-400">-</span>
                </template>
              </el-table-column>
              <el-table-column label="操作" width="320" fixed="right">
                <template #default="{ row }">
                  <div class="flex items-center gap-2">
                    <el-button type="primary" link size="small" @click="viewActionDetail(row.id)">
                      <template #icon><Icon icon="mdi:eye" /></template>
                      查看
                    </el-button>
                    <el-button
                      v-if="REPLAYABLE_ACTION_STATUSES.has(row.status)"
                      :type="RETRYABLE_ACTION_STATUSES.has(row.status) ? 'warning' : 'success'"
                      link
                      size="small"
                      :loading="retryingActionId === row.id"
                      @click="replayAction(row)"
                    >
                      <template #icon>
                        <Icon :icon="RETRYABLE_ACTION_STATUSES.has(row.status) ? 'mdi:refresh' : 'mdi:replay'" />
                      </template>
                      {{ RETRYABLE_ACTION_STATUSES.has(row.status) ? '重试' : '重新执行' }}
                    </el-button>
                    <el-button
                      v-if="row.status === ACTION_STATUS.RUNNING"
                      type="warning"
                      link
                      size="small"
                      @click="pauseAction(row.id)"
                    >
                      <template #icon><Icon icon="mdi:pause" /></template>
                      暂停
                    </el-button>
                    <el-button
                      v-if="row.status === ACTION_STATUS.PAUSED"
                      type="success"
                      link
                      size="small"
                      @click="resumeAction(row.id)"
                    >
                      <template #icon><Icon icon="mdi:play" /></template>
                      恢复
                    </el-button>
                    <el-button
                      v-if="[ACTION_STATUS.RUNNING, ACTION_STATUS.PAUSED].includes(row.status) || (row.status === ACTION_STATUS.READY && row.start_blocked_reason)"
                      type="danger"
                      link
                      size="small"
                      @click="stopAction(row.id)"
                    >
                      <template #icon><Icon icon="mdi:stop" /></template>
                      停止
                    </el-button>
                    <el-button v-if="hasPerm(PERM.operations.action.instance.delete) && deletableStatuses.has(row.status)" :loading="deletingId === row.id" type="danger" link size="small" @click="deleteAction(row.id)">
                      <template #icon><Icon icon="mdi:delete" /></template>
                      删除
                    </el-button>
                  </div>
                </template>
              </el-table-column>
            </el-table>
          </div>
        </div>

        <!-- 分页 -->
        <div v-if="actions.length > 0" class="p-6 border-t border-gray-200 flex justify-center">
          <el-pagination
            v-model:current-page="pagination.page"
            v-model:page-size="pagination.pageSize"
            :page-sizes="[10, 20, 50, 100]"
            :total="pagination.total"
            layout="total, sizes, prev, pager, next, jumper"
            @current-change="handlePageChange"
            @size-change="handlePageSizeChange"
          />
        </div>
      </div>
    </div>
    </template>
  </div>
</template>

<script setup>
defineOptions({ name: 'ActionHistory' })
import { ref, onMounted, onUnmounted, onActivated, onDeactivated } from 'vue'
import { useRouter } from 'vue-router'
import { Icon } from '@iconify/vue'
import Header from '@/components/Header.vue'
import FunctionalPageHeader from '@/components/page-header/FunctionalPageHeader.vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  formatDateTime,
  formatDuration,
  getStatusText,
  getStatusTagType,
  getStatusDotClass,
  ACTION_STATUS
} from '@/utils/action'
import { PERM } from '@/utils/permissions'
import { hasPerm } from '@/utils/permissionKit'
import { actionApi } from '@/api/action'
import { getPaginatedData } from '@/utils/request'
import { useMobileViewport } from '@/composables/useMobileViewport'
import MobileSheet from '@/components/mobile/MobileSheet.vue'
import MobileActionCard from '@/components/action/mobile/MobileActionCard.vue'
import { useMobileActionOperations } from '@/components/action/mobile/actionOperations'
import { fetchMobileActionPage } from '@/components/action/mobile/mobileActionData'
import '@/components/action/mobile/mobile-action.css'

const router = useRouter()
const { isMobile } = useMobileViewport()
const mobileDateVisible = ref(false)
const mobileDateFrom = ref('')
const mobileDateTo = ref('')
const mobileHistoryError = ref('')
const { busyId: mobileBusyId, operateAction } = useMobileActionOperations({ onUpdated: () => fetchActions(false) })

const SCHEDULING_MODE_TAG_CLASSES = Object.freeze({
  barrier: 'border-blue-200! bg-blue-50! text-blue-600!',
  streaming: 'border-violet-200! bg-violet-50! text-violet-600!'
})
const UNSUCCESSFUL_TERMINAL_STATUSES = new Set([
  ACTION_STATUS.FAILED,
  ACTION_STATUS.TIMEOUT,
  ACTION_STATUS.CANCELLED,
  ACTION_STATUS.STOPPED
])
const ACTION_PROGRESS_STATUSES = new Set([
  ACTION_STATUS.RUNNING,
  ACTION_STATUS.PAUSED,
  ACTION_STATUS.COMPLETED,
  ACTION_STATUS.PARTIALLY_COMPLETED,
  ...UNSUCCESSFUL_TERMINAL_STATUSES
])
const RETRYABLE_ACTION_STATUSES = new Set([
  ACTION_STATUS.FAILED,
  ACTION_STATUS.TIMEOUT
])
const REPLAYABLE_ACTION_STATUSES = new Set([
  ...RETRYABLE_ACTION_STATUSES,
  ACTION_STATUS.COMPLETED,
  ACTION_STATUS.PARTIALLY_COMPLETED
])

const loading = ref(false)
const viewMode = ref('card')
const retryingActionId = ref(null)

const filters = ref({
  keyword: '',
  status: '',
  dateRange: null
})

const pagination = ref({
  page: 1,
  pageSize: 20,
  total: 0
})

const statistics = ref({
  total: 0,
  completed: 0,
  partiallyCompleted: 0,
  running: 0,
  failed: 0
})

const actions = ref([])
const deletingId = ref('')
const deletableStatuses = new Set([...REPLAYABLE_ACTION_STATUSES, ...UNSUCCESSFUL_TERMINAL_STATUSES])
let isFetchingActions = false
let fetchActionsQueued = false
let queuedShowLoading = false

const fetchActions = async (showLoading = true) => {
  if (isFetchingActions) {
    fetchActionsQueued = true
    queuedShowLoading ||= showLoading
    return
  }

  isFetchingActions = true
  if (showLoading) loading.value = true
  try {
    const params = {
      page: pagination.value.page,
      page_size: pagination.value.pageSize
    }
    if (filters.value.keyword.trim()) params.keyword = filters.value.keyword.trim()
    if (filters.value.status) params.status = filters.value.status
    if (Array.isArray(filters.value.dateRange) && filters.value.dateRange.length === 2) {
      const createdFrom = new Date(filters.value.dateRange[0])
      const createdTo = new Date(filters.value.dateRange[1])
      createdFrom.setHours(0, 0, 0, 0)
      createdTo.setHours(23, 59, 59, 999)
      params.created_from = createdFrom.toISOString()
      params.created_to = createdTo.toISOString()
    }
    
    const [result, summaryResponse] = await Promise.all([
      (isMobile.value ? fetchMobileActionPage : getPaginatedData)(actionApi.getActionHistory, params),
      actionApi.getActionHistorySummary(showLoading ? {} : { silent: true }).catch(() => null)
    ])
    
    mobileHistoryError.value = ''
    actions.value = (result.items || [])
      .map(item => ({
        ...item,
        startTime: item.start_at || null,
        endTime: item.finished_at || null,
        completedSteps: item.completed_steps || 0,
        totalSteps: item.total_steps || 0,
        duration: item.duration ? item.duration * 1000 : 0,
        schedulingMode: item.scheduling_mode === 'streaming' ? 'streaming' : 'barrier'
      }))
    
    pagination.value.total = result.pagination.total
    pagination.value.page = result.pagination.page
    pagination.value.pageSize = result.pagination.pageSize
    
    if (summaryResponse?.code === 0 && summaryResponse.data) {
      statistics.value = {
        total: summaryResponse.data.total || 0,
        completed: summaryResponse.data.completed || 0,
        partiallyCompleted: summaryResponse.data.partially_completed || 0,
        running: summaryResponse.data.running || 0,
        failed: summaryResponse.data.failed || 0
      }
    }
  } catch (error) {
    mobileHistoryError.value = actions.value.length && !showLoading ? '更新失败，当前仍显示上次记录，可点击刷新重试。' : '行动记录加载失败，请点击刷新重试。'
    console.error('获取行动历史失败:', error)
    if (showLoading) actions.value = []
  } finally {
    if (showLoading) loading.value = false
    isFetchingActions = false
    if (fetchActionsQueued) {
      const shouldShowLoading = queuedShowLoading
      fetchActionsQueued = false
      queuedShowLoading = false
      if (pageActive) void fetchActions(shouldShowLoading)
    }
  }
}

const handleFilterChange = () => {
  pagination.value.page = 1
  fetchActions()
}

const handlePageChange = (page) => {
  pagination.value.page = page
  fetchActions()
}

const handlePageSizeChange = (pageSize) => {
  pagination.value.pageSize = pageSize
  pagination.value.page = 1
  fetchActions()
}

const viewActionDetail = (actionId) => {
  router.push(`/action/${actionId}`)
}

const pauseAction = async (actionId) => {
  try {
    await ElMessageBox.confirm('确定要暂停此行动吗？', '确认暂停', {
      confirmButtonText: '确定',
      cancelButtonText: '取消',
      type: 'warning'
    })
    const response = await actionApi.pauseAction(actionId)
    ElMessage.success(response.message || '行动已暂停')
    await fetchActions(false)
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') {
      ElMessage.error(error?.message || '暂停行动失败')
    }
  }
}

const resumeAction = async (actionId) => {
  try {
    const response = await actionApi.resumeAction(actionId)
    ElMessage.success(response.message || '行动已恢复')
    await fetchActions(false)
  } catch (error) {
    ElMessage.error(error?.message || '恢复行动失败')
  }
}

const stopAction = async (actionId) => {
  try {
    await ElMessageBox.confirm('确定要停止此行动吗？此操作不可恢复。', '确认停止', {
      confirmButtonText: '确定停止',
      cancelButtonText: '取消',
      type: 'warning'
    })
    const response = await actionApi.stopAction(actionId)
    if (response.code !== 0) throw new Error(response.message || '停止行动失败')
    ElMessage.success(response.message || '行动已停止')
    await fetchActions(false)
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') {
      ElMessage.error(error?.message || '停止行动失败')
    }
  }
}

const replayAction = async (action) => {
  if (retryingActionId.value !== null) return

  const operationText = RETRYABLE_ACTION_STATUSES.has(action.status) ? '重试' : '重新执行'

  try {
    await ElMessageBox.confirm(
      `确定要${operationText}此行动吗？系统将基于执行快照创建并启动一个新行动。`,
      `确认${operationText}`,
      {
        confirmButtonText: `确定${operationText}`,
        cancelButtonText: '取消',
        type: 'warning'
      }
    )
  } catch {
    return
  }

  retryingActionId.value = action.id
  try {
    const response = await actionApi.retryAction(action.id)
    if (!response.data?.action_id) throw new Error(response.message || `${operationText}失败`)
    ElMessage.success('新行动已创建并开始执行')
    await fetchActions(false)
  } catch (error) {
    ElMessage.error(error?.message || `${operationText}失败`)
  } finally {
    retryingActionId.value = null
  }
}

/** """删除已结束行动，成功后重读列表和汇总。""" */
const deleteAction = async (actionId) => {
  if (deletingId.value || !hasPerm(PERM.operations.action.instance.delete)) return
  deletingId.value = actionId
  try {
    await ElMessageBox.confirm('将永久删除该行动、子行动、运行记录和日志。保留蓝图、调度计划和采集结果。', '删除历史行动', {
      customClass: 'touch-confirm', confirmButtonText: '确定删除', cancelButtonText: '取消', type: 'warning'
    })
    await actionApi.deleteAction(actionId)
    ElMessage.success('行动已删除')
    if (actions.value.length === 1 && pagination.value.page > 1) pagination.value.page--
    if (pageActive) await fetchActions(false)
  } catch {
    // 请求失败时保留原记录。
  } finally {
    deletingId.value = ''
  }
}

let pollingInterval = null
let pageActive = true

const startPolling = () => {
  if (pollingInterval || !pageActive) return

  pollingInterval = window.setInterval(() => {
    fetchActions(false)
  }, 3000)
}

const stopPolling = () => {
  if (!pollingInterval) return

  window.clearInterval(pollingInterval)
  pollingInterval = null
}

const handleVisibilityChange = () => {
  if (document.hidden) {
    stopPolling()
    return
  }

  fetchActions(false)
  startPolling()
}

onMounted(() => {
  fetchActions()
  startPolling()
  document.addEventListener('visibilitychange', handleVisibilityChange)
})

onUnmounted(() => {
  pageActive = false
  stopPolling()
  document.removeEventListener('visibilitychange', handleVisibilityChange)
})

onDeactivated(() => {
  mobileDateVisible.value = false
  pageActive = false
  stopPolling()
  document.removeEventListener('visibilitychange', handleVisibilityChange)
})

onActivated(() => {
  if (pageActive) return
  pageActive = true
  fetchActions(false)
  startPolling()
  document.addEventListener('visibilitychange', handleVisibilityChange)
})
</script>
