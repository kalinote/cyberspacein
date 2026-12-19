<template>
  <ConfigCenterLayout
    title-prefix="行动资源"
    title-suffix="配置中心"
    subtitle="统一管理行动资源，包括代理网络、账号和行动节点"
    sidebar-title="资源类型"
    :nav-items="resourceTabs"
    v-model="activeTab"
    v-model:expanded-keys="expandedTabKeys"
    :get-badge="getResourceCount"
  >
    <template #actions>
      <div class="flex items-center gap-3">
        <div class="bg-white rounded-lg px-4 py-2 shadow-sm border border-blue-100 flex items-center gap-3">
          <Icon icon="mdi:chart-tree" class="text-blue-600 text-xl" />
          <div>
            <p class="text-xs text-gray-500">行动节点</p>
            <p class="text-lg font-bold text-gray-900">{{ statistics.node_count }}</p>
          </div>
        </div>
        <div class="bg-white rounded-lg px-4 py-2 shadow-sm border border-green-100 flex items-center gap-3">
          <Icon icon="mdi:cog" class="text-green-600 text-xl" />
          <div>
            <p class="text-xs text-gray-500">基础组件</p>
            <p class="text-lg font-bold text-gray-900">{{ statistics.base_component_count }}</p>
          </div>
        </div>
      </div>
    </template>
    <template #toolbar>
      <router-link v-if="activeTab === 'baseComponents'" class="block p-3 text-blue-700" to="/studio/components">组件工作台 · 调试、模板与运行历史 →</router-link>
      <div v-if="isMobile" class="mobile-config-toolbar">
        <el-input v-model="searchKeyword" :placeholder="activeTab === 'encapsulatedNodes' ? '搜索封装节点' : '筛选当前资源'" aria-label="筛选行动资源" clearable><template #prefix><Icon icon="mdi:magnify" /></template></el-input>
        <div class="mobile-config-toolbar-actions"><el-button @click="mobileResources?.load()"><Icon icon="mdi:refresh" />刷新</el-button><el-button v-if="canCreateActiveTab" type="primary" @click="mobileResources?.openEditor()"><Icon icon="mdi:plus" />新增{{ currentTabLabel }}</el-button></div>
      </div>
      <div v-else class="bg-white px-6 py-4 border-b border-gray-200 flex items-center justify-between">
        <div class="flex items-center gap-3">
          <Icon :icon="currentTabIcon" class="text-2xl text-blue-600" />
          <h2 class="text-xl font-bold text-gray-900">{{ currentTabLabel }}</h2>
        </div>
        <div class="flex items-center gap-3">
          <el-select v-if="activeTab === 'accounts'" v-model="accountFilterPlatformId" clearable filterable
            placeholder="全部平台" aria-label="筛选采集平台" style="width: 160px" @change="handleAccountPageChange(1)">
            <el-option v-for="p in platformOptions" :key="p.id" :label="p.name" :value="p.id" />
          </el-select>
          <el-input
            v-model="searchKeyword"
            placeholder="搜索资源..."
            clearable
            class="w-64"
          >
            <template #prefix>
              <Icon icon="mdi:magnify" class="text-gray-400" />
            </template>
          </el-input>
          <el-button v-if="canCreateActiveTab" type="primary" @click="handleAdd(activeTab)">
            <template #icon>
              <Icon icon="mdi:plus" />
            </template>
            创建{{ currentTabLabel }}
          </el-button>
        </div>
      </div>
    </template>
          <MobileActionResources v-if="isMobile || mobileResourceOverlayOpen" v-show="isMobile" ref="mobileResources" :active-tab="activeTab" :keyword="searchKeyword" :label="currentTabLabel" @handle-detail="handleViewHandle" @overlay-change="mobileResourceOverlayOpen = $event" @changed="mobileResourceRevision++; hasPerm(PERM.operations.action.config.read) && fetchStatistics()" />
          <template v-if="!isMobile">
          <!-- 节点列表 -->
          <div v-if="activeTab === 'nodes'" class="space-y-4">
            <div v-loading="loading" :element-loading-text="'加载中...'" class="min-h-50">
              <div
                v-for="(node, index) in filteredNodeList"
                :key="index"
                class="bg-white rounded-xl border border-gray-200 shadow-sm hover:shadow-md transition-shadow p-6 mb-4"
              >
              <div class="flex items-start justify-between">
                <div class="flex items-start gap-4 flex-1">
                  <div 
                    class="w-12 h-12 rounded-xl flex items-center justify-center shrink-0"
                    :class="getNodeBgClass(node)"
                  >
                    <div 
                      class="w-6 h-6 rounded-full"
                      :class="getNodeColorClass(node)"
                    ></div>
                  </div>
                  <div class="flex-1">
                    <div class="flex items-center gap-3 mb-2">
                      <h3 class="text-lg font-bold text-gray-900">{{ node.name }}</h3>
                      <el-tag 
                        size="small"
                        class="border-0"
                        :class="getNodeTagClass(node)"
                      >
                        {{ node.type }}
                      </el-tag>
                      <el-tag size="small" class="border-0">
                        v{{ node.version }}
                      </el-tag>
                      <el-tag v-if="node.definition_origin === 'backend_builtin'" size="small" type="warning">
                        系统内置
                      </el-tag>
                      <el-tag v-else-if="node.node_kind === 'encapsulated'" size="small" type="success">
                        封装节点
                      </el-tag>
                      <el-tag size="small" :type="node.enabled ? 'success' : 'danger'">
                        {{ node.enabled ? '已启用' : '已禁用' }}
                      </el-tag>
                    </div>
                    <p class="text-sm text-gray-600 mb-3">{{ node.description }}</p>
                    <div class="flex items-center gap-6 text-sm">
                      <div v-if="node.node_kind === 'ordinary'" class="flex items-center gap-2">
                        <Icon icon="mdi:power-plug" class="text-blue-500" />
                        <span class="text-gray-600">接口数量:</span>
                        <span class="font-medium text-gray-900">{{ node.handles?.length || 0 }}</span>
                      </div>
                      <div class="flex items-center gap-2">
                        <Icon icon="mdi:form-textbox" class="text-green-500" />
                        <span class="text-gray-600">输入项:</span>
                        <span class="font-medium text-gray-900">{{ node.inputs?.length || 0 }}</span>
                      </div>
                      <div class="flex items-center gap-2">
                        <Icon icon="mdi:identifier" class="text-purple-500" />
                        <span class="text-gray-600">节点ID:</span>
                        <span class="font-mono text-xs text-gray-900">{{ node.id }}</span>
                      </div>
                    </div>
                  </div>
                </div>
                <div class="flex items-center gap-2 ml-4">
                  <el-button v-if="hasPerm(PERM.operations.action.node.read)" type="primary" link @click="handleView(node)">
                    <template #icon>
                      <Icon icon="mdi:eye" />
                    </template>
                    查看
                  </el-button>
                  <el-button
                    v-if="node.definition_origin === 'backend_builtin' && hasPerm(PERM.operations.action.node.nativeStatusUpdate)"
                    :type="node.enabled ? 'danger' : 'success'"
                    link
                    @click="handleToggleNativeNode(node)"
                  >
                    {{ node.enabled ? '禁用' : '启用' }}
                  </el-button>
                  <el-button v-if="node.definition_origin === 'user' && hasPerm(PERM.operations.action.node.update)" type="primary" link @click="handleEdit(node)">
                    <template #icon>
                      <Icon icon="mdi:pencil" />
                    </template>
                    编辑
                  </el-button>
                  <el-button v-if="node.definition_origin === 'user' && hasPerm(PERM.operations.action.node.delete)" type="danger" link @click="handleDelete(node)">
                    <template #icon>
                      <Icon icon="mdi:delete" />
                    </template>
                    删除
                  </el-button>
                </div>
              </div>
              </div>

              <div v-if="!loading && filteredNodeList.length === 0" class="flex flex-col items-center justify-center py-16">
                <Icon icon="mdi:inbox" class="text-6xl text-gray-300 mb-4" />
                <p class="text-gray-500">暂无数据</p>
              </div>
            </div>
          </div>

          <EncapsulatedNodeManager
            :key="mobileResourceRevision"
            v-else-if="activeTab === 'encapsulatedNodes'"
            :keyword="searchKeyword"
          />

          <!-- 基础组件列表 -->
          <div v-else-if="activeTab === 'baseComponents'" class="space-y-4">
            <div v-loading="loading" :element-loading-text="'加载中...'" class="min-h-50">
              <div
                v-for="(component, index) in filteredComponentList"
                :key="index"
                class="bg-white rounded-xl border border-gray-200 shadow-sm hover:shadow-md transition-shadow p-6 mb-4"
              >
                <div class="flex items-start justify-between">
                  <div class="flex items-start gap-4 flex-1">
                    <div 
                      class="w-12 h-12 rounded-xl flex items-center justify-center shrink-0"
                      :class="getComponentStatusBgClass(component.status)"
                    >
                      <Icon 
                        :icon="getComponentStatusIcon(component.status)" 
                        class="text-2xl"
                        :class="getComponentStatusIconClass(component.status)"
                      />
                    </div>
                    <div class="flex-1">
                      <div class="flex items-center gap-3 mb-2">
                        <h3 class="text-lg font-bold text-gray-900">{{ component.name }}</h3>
                        <el-tag 
                          :type="getComponentStatusTagType(component.status)" 
                          size="small"
                          class="border-0"
                        >
                          {{ getComponentStatusText(component.status) }}
                        </el-tag>
                      </div>
                      <p class="text-sm text-gray-600 mb-3">{{ component.description }}</p>
                      <div class="flex items-center gap-6 text-sm flex-wrap">
                        <div class="flex items-center gap-2">
                          <Icon icon="mdi:play-circle" class="text-blue-500" />
                          <span class="text-gray-600">总运行次数:</span>
                          <span class="font-medium text-gray-900">{{ component.total_runs }}</span>
                        </div>
                        <div class="flex items-center gap-2">
                          <Icon icon="mdi:clock-outline" class="text-green-500" />
                          <span class="text-gray-600">平均运行时间:</span>
                          <span class="font-medium text-gray-900">{{ component.average_runtime }}秒</span>
                        </div>
                        <div class="flex items-center gap-2">
                          <Icon icon="mdi:calendar-clock" class="text-purple-500" />
                          <span class="text-gray-600">最后运行:</span>
                          <span class="font-medium text-gray-900">{{ formatDateTime(component.last_run_at, { defaultValue: '未运行' }) }}</span>
                        </div>
                        <div class="flex items-center gap-2">
                          <Icon icon="mdi:identifier" class="text-orange-500" />
                          <span class="text-gray-600">组件ID:</span>
                          <span class="font-mono text-xs text-gray-900">{{ component.id }}</span>
                        </div>
                      </div>
                    </div>
                  </div>
                  <div class="flex items-center gap-2 ml-4">
                    <el-button v-if="hasPerm(PERM.operations.action.node.read)" type="primary" link @click="handleView(component)">
                      <template #icon>
                        <Icon icon="mdi:eye" />
                      </template>
                      查看
                    </el-button>
                    <router-link class="text-blue-600" :to="{ path: '/studio/components', query: { component: component.id } }">独立运行</router-link>
                  </div>
                </div>
              </div>

              <div v-if="!loading && filteredComponentList.length === 0" class="flex flex-col items-center justify-center py-16">
                <Icon icon="mdi:inbox" class="text-6xl text-gray-300 mb-4" />
                <p class="text-gray-500">暂无数据</p>
              </div>
            </div>

            <div v-if="!searchKeyword && componentList.length > 0" class="flex justify-center mt-6">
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

          <!-- 节点接口配置列表 -->
          <div v-else-if="activeTab === 'nodeHandles'" class="space-y-4">
            <div v-loading="loading" :element-loading-text="'加载中...'" class="min-h-50">
              <div
                v-for="(handle, index) in filteredHandleList"
                :key="index"
                class="bg-white rounded-xl border border-gray-200 shadow-sm hover:shadow-md transition-shadow p-6 mb-4"
              >
                <div class="flex items-start justify-between">
                  <div class="flex items-start gap-4 flex-1">
                    <div 
                      class="w-12 h-12 rounded-xl flex items-center justify-center shrink-0 bg-blue-100"
                    >
                      <div 
                        class="w-6 h-6 rounded-full"
                        :style="{ backgroundColor: handle.color || '#409EFF' }"
                      ></div>
                    </div>
                    <div class="flex-1">
                      <div class="flex items-center gap-3 mb-2">
                        <h3 class="text-lg font-bold text-gray-900">{{ handle.label }}</h3>
                        <el-tag 
                          :type="handle.type === 'value' ? 'success' : 'primary'"
                          size="small"
                          class="border-0"
                        >
                          {{ handle.type === 'value' ? '值类型' : '引用类型' }}
                        </el-tag>
                      </div>
                      <p class="text-sm text-gray-600 mb-3">{{ handle.handle_name }}</p>
                      <div class="flex items-center gap-6 text-sm flex-wrap">
                        <div class="flex items-center gap-2">
                          <Icon icon="mdi:palette" class="text-blue-500" />
                          <span class="text-gray-600">颜色:</span>
                          <div 
                            class="w-4 h-4 rounded border border-gray-300"
                            :style="{ backgroundColor: handle.color || '#409EFF' }"
                          ></div>
                          <span class="font-mono text-xs text-gray-900">{{ handle.color || '#409EFF' }}</span>
                        </div>
                        <div class="flex items-center gap-2">
                          <Icon icon="mdi:identifier" class="text-purple-500" />
                          <span class="text-gray-600">接口ID:</span>
                          <span class="font-mono text-xs text-gray-900">{{ handle.id }}</span>
                        </div>
                      </div>
                    </div>
                  </div>
                  <div class="flex items-center gap-2 ml-4">
                    <el-button v-if="hasPerm(PERM.operations.action.config.read)" type="primary" link @click="handleViewHandle(handle)">
                      <template #icon>
                        <Icon icon="mdi:eye" />
                      </template>
                      查看
                    </el-button>
                  </div>
                </div>
              </div>

              <div v-if="!loading && filteredHandleList.length === 0" class="flex flex-col items-center justify-center py-16">
                <Icon icon="mdi:inbox" class="text-6xl text-gray-300 mb-4" />
                <p class="text-gray-500">暂无数据</p>
              </div>
            </div>

            <div v-if="!searchKeyword && handleList.length > 0" class="flex justify-center mt-6">
              <el-pagination
                v-model:current-page="handlePagination.page"
                v-model:page-size="handlePagination.pageSize"
                :page-sizes="[10, 20, 50, 100]"
                :total="handlePagination.total"
                layout="total, sizes, prev, pager, next, jumper"
                @current-change="handleHandlePageChange"
                @size-change="handleHandlePageSizeChange"
              />
            </div>
          </div>

          <!-- 采集账号列表 -->
          <div v-else-if="activeTab === 'accounts'" class="space-y-4">
            <div v-loading="loading" :element-loading-text="'加载中...'" class="min-h-50">
              <div
                v-for="(account, index) in filteredAccountList"
                :key="account.id"
                class="bg-white rounded-xl border border-gray-200 shadow-sm hover:shadow-md transition-shadow p-6 mb-4"
              >
                <div class="flex items-start justify-between">
                  <div class="flex items-start gap-4 flex-1">
                    <div
                      class="w-12 h-12 rounded-xl flex items-center justify-center shrink-0"
                      :class="getAccountStatusBgClass(account.status)"
                    >
                      <Icon
                        :icon="getAccountStatusIcon(account.status)"
                        class="text-2xl"
                        :class="getAccountStatusIconClass(account.status)"
                      />
                    </div>
                    <div class="flex-1">
                      <div class="flex items-center gap-3 mb-2">
                        <h3 class="text-lg font-bold text-gray-900">{{ account.account_name }}</h3>
                        <el-tag
                          :type="getAccountStatusTagType(account.status)"
                          size="small"
                          class="border-0"
                        >
                          {{ getAccountStatusText(account.status) }}
                        </el-tag>
                        <span class="text-sm text-gray-500">
                          {{ getPlatformName(account.platform_id) }}
                        </span>
                        <el-tag v-if="account.enabled === false" type="info" size="small">已停用</el-tag>
                        <el-tag v-if="account.active_alerts" size="small" type="danger">{{ account.active_alerts }} 条活动告警</el-tag>
                      </div>
                      <div class="mb-2 flex flex-wrap gap-3 text-sm text-slate-600">
                        <span>{{ loginStates[account.login_state] || '未登录' }}</span>
                        <span>{{ account.is_busy ? '使用中' : '空闲' }}</span>
                        <span v-if="account.retry_at" class="text-amber-700">最早重试 {{ formatDateTime(account.retry_at) }}</span>
                        <span v-if="account.last_checked_at">最近核验 {{ formatDateTime(account.last_checked_at) }}</span>
                      </div>
                      <div class="flex items-center gap-6 text-sm flex-wrap">
                        <div class="flex items-center gap-2">
                          <Icon icon="mdi:identifier" class="text-gray-500" />
                          <span class="text-gray-600">账号ID:</span>
                          <span class="font-mono text-xs text-gray-900">{{ account.id }}</span>
                        </div>
                        <div class="flex items-center gap-2">
                          <Icon icon="mdi:calendar-clock" class="text-gray-500" />
                          <span class="text-gray-600">更新时间:</span>
                          <span class="font-medium text-gray-900">{{ formatDateTime(account.updated_at, { defaultValue: '-' }) }}</span>
                        </div>
                      </div>
                    </div>
                  </div>
                  <div class="flex items-center gap-2 ml-4">
                    <el-button v-if="hasPerm(PERM.operations.action.account.detailRead)" type="primary" link @click="handleViewAccount(account)">
                      <template #icon>
                        <Icon icon="mdi:eye" />
                      </template>
                      详情与管理
                    </el-button>
                    <el-button v-if="hasPerm(PERM.operations.action.account.update) && hasPerm(PERM.operations.action.account.detailRead)" type="primary" link @click="handleEditAccount(account)">
                      <template #icon>
                        <Icon icon="mdi:pencil" />
                      </template>
                      编辑
                    </el-button>
                    <el-button v-if="hasPerm(PERM.operations.action.account.delete)" type="danger" link @click="handleDeleteAccount(account)">
                      <template #icon>
                        <Icon icon="mdi:delete" />
                      </template>
                      删除
                    </el-button>
                  </div>
                </div>
              </div>
              <div v-if="!loading && filteredAccountList.length === 0" class="flex flex-col items-center justify-center py-16">
                <Icon icon="mdi:inbox" class="text-6xl text-gray-300 mb-4" />
                <p class="text-gray-500">暂无采集账号</p>
              </div>
            </div>
            <div v-if="accountList.length > 0" class="flex justify-center mt-6">
              <el-pagination
                v-model:current-page="accountPagination.page"
                v-model:page-size="accountPagination.pageSize"
                :page-sizes="[10, 20, 50, 100]"
                :total="accountPagination.total"
                layout="total, sizes, prev, pager, next, jumper"
                @current-change="handleAccountPageChange"
                @size-change="handleAccountPageSizeChange"
              />
            </div>
          </div>

          <div v-else class="flex flex-col items-center justify-center py-16">
            <Icon icon="mdi:wrench" class="text-6xl text-gray-300 mb-4" />
            <p class="text-gray-500 text-lg mb-2">功能开发中</p>
            <p class="text-gray-400 text-sm">{{ currentTabLabel }}管理功能即将上线</p>
          </div>
          </template>
  </ConfigCenterLayout>

  <el-dialog :model-value="!!componentDetail" title="基础组件详情" width="560px" @close="componentDetail = null">
    <el-descriptions v-if="componentDetail" :column="1" border>
      <el-descriptions-item label="组件名称">{{ componentDetail.name }}</el-descriptions-item>
      <el-descriptions-item label="组件 ID">{{ componentDetail.id }}</el-descriptions-item>
      <el-descriptions-item label="说明">{{ componentDetail.description || '—' }}</el-descriptions-item>
      <el-descriptions-item label="最近状态">{{ getComponentStatusText(componentDetail.status) || '—' }}</el-descriptions-item>
      <el-descriptions-item label="最近运行">{{ formatDateTime(componentDetail.last_run_at, { defaultValue: '未运行' }) }}</el-descriptions-item>
      <el-descriptions-item label="运行次数">{{ componentDetail.total_runs }}</el-descriptions-item>
      <el-descriptions-item label="平均耗时">{{ componentDetail.average_runtime }} 秒</el-descriptions-item>
    </el-descriptions>
  </el-dialog>

  <el-dialog :model-value="!!handleDraft" title="节点接口详情" :class="{ 'phone-handle-editor': isMobile }" width="590px" :fullscreen="isMobile"
    :close-on-click-modal="false" :close-on-press-escape="!handleBusy" :show-close="!handleBusy"
    append-to-body destroy-on-close @close="handleDraft = null">
    <template v-if="handleDraft">
      <h3 class="font-semibold break-all">{{ handleDraft.handle_name }} · {{ handleDraft.type === 'reference' ? '引用类型' : '值类型' }}</h3>
      <p class="my-2 text-sm break-all">接口 ID：{{ handleDraft.id }}</p>
      <p class="mb-4 text-sm break-all">兼容接口：{{ handleDraft.other_compatible_interfaces?.join('、') || '无' }}</p>
      <el-form :label-position="isMobile ? 'top' : 'left'" label-width="86px" :disabled="handleBusy || !hasPerm(PERM.operations.action.config.update)">
        <el-form-item label="显示标签"><el-input v-model="handleDraft.label" maxlength="100" /></el-form-item>
        <el-form-item label="颜色"><input v-if="isMobile" v-model="handleDraft.color" type="color" aria-label="接口颜色" class="h-12 w-16" /><el-color-picker v-else v-model="handleDraft.color" color-format="hex" /><span class="ml-3">{{ handleDraft.color }}</span></el-form-item>
        <el-form-item label="自定义样式">
          <KeyValueEditor v-model="handleDraft.custom_style" :disabled="handleBusy || !hasPerm(PERM.operations.action.config.update)" />
        </el-form-item>
      </el-form>
    </template>
    <template #footer>
      <div :class="isMobile ? 'flex justify-between gap-2' : 'flex justify-end gap-2'">
        <el-button v-if="hasPerm(PERM.operations.action.config.delete)" type="danger" text :disabled="handleBusy" @click="submitHandle(true)">删除</el-button>
        <el-button :disabled="handleBusy" @click="handleDraft = null">关闭</el-button>
        <el-button v-if="hasPerm(PERM.operations.action.config.update)" type="primary" :loading="handleBusy" @click="submitHandle(false)">保存</el-button>
      </div>

    </template>
  </el-dialog>

    <!-- 新增行动节点弹窗 -->
    <el-dialog
      v-model="dialogVisible"
      :title="nodeDialogMode === 'edit' ? '编辑行动节点' : '新增行动节点'"
      width="900px"
      :close-on-click-modal="false"
      @open="handleDialogOpen"
      @closed="handleDialogClosed"
    >
      <div v-loading="nodeDialogMode === 'edit' && nodeFormLoading" :element-loading-text="'加载节点数据...'" class="min-h-50">
      <el-form
        v-show="!(nodeDialogMode === 'edit' && nodeFormLoading)"
        ref="formRef"
        :model="formData"
        :rules="formRules"
        label-width="120px"
        class="max-h-[70vh] overflow-y-auto pr-2"
      >
        <!-- 基础字段 -->
        <div class="mb-6">
          <h3 class="text-lg font-semibold text-gray-800 mb-4 pb-2 border-b border-gray-200">基础信息</h3>
          <el-form-item label="节点名称" prop="name">
            <el-input v-model="formData.name" placeholder="请输入节点名称" />
          </el-form-item>
          <el-form-item label="节点描述" prop="description">
            <el-input
              v-model="formData.description"
              type="textarea"
              :rows="3"
              placeholder="请输入节点类型描述"
            />
          </el-form-item>
          <el-form-item label="节点类型" prop="type">
            <el-select
              v-model="formData.type"
              placeholder="请选择节点类型"
              class="w-full"
              :loading="nodeTypeOptionsLoading"
            >
              <el-option
                v-for="opt in nodeTypeOptions"
                :key="opt.value"
                :label="opt.label"
                :value="opt.value"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="版本号" prop="version">
            <el-input v-model="formData.version" placeholder="请输入版本号" />
          </el-form-item>
          <el-form-item label="关联组件" prop="related_components">
            <el-select
              v-model="formData.related_components"
              multiple
              placeholder="请选择关联组件"
              class="w-full"
              :loading="componentsLoading"
            >
              <el-option
                v-for="component in componentListForSelect"
                :key="component.id"
                :label="component.name"
                :value="component.id"
              />
            </el-select>
          </el-form-item>
          <div v-if="formData.related_components.length" class="mb-5 rounded-lg border border-gray-200 bg-gray-50 p-3">
            <div class="mb-2 text-sm font-medium text-gray-700">组件超时设置</div>
            <div
              v-for="componentId in formData.related_components"
              :key="componentId"
              class="mb-2 flex items-center justify-between gap-3 last:mb-0"
            >
              <span class="min-w-0 flex-1 truncate text-sm text-gray-600">
                {{ componentNameMap[componentId] || componentId }}
              </span>
              <el-input-number
                v-model="formData.component_timeouts[componentId]"
                :min="0"
                :step="1"
                controls-position="right"
                class="w-44"
              />
            </div>
            <div class="mt-2 text-xs text-gray-400">单位为秒，设置为 0 时该组件不限制运行时间</div>
          </div>
          <el-form-item label="默认配置" prop="default_configs">
            <KeyValueEditor v-model="formData.default_configs" />
          </el-form-item>
        </div>

        <!-- Handles -->
        <div class="mb-6">
          <div class="flex items-center justify-between mb-4 pb-2 border-b border-gray-200">
            <h3 class="text-lg font-semibold text-gray-800">接口配置</h3>
            <el-button type="primary" size="small" @click="addHandle">
              <template #icon>
                <Icon icon="mdi:plus" />
              </template>
              添加接口
            </el-button>
          </div>
          <div v-if="formData.handles.length === 0" class="text-center py-8 text-gray-400">
            <p>暂无接口配置，请点击上方按钮添加</p>
          </div>
          <div v-for="(handle, index) in formData.handles" :key="index" class="mb-4 p-4 border border-gray-200 rounded-lg bg-gray-50 hover:bg-gray-100 transition-colors">
            <div class="flex items-center justify-between mb-3">
              <span class="text-sm font-medium text-gray-700">接口 #{{ index + 1 }}</span>
              <el-button type="danger" size="small" link @click="removeHandle(index)">
                <template #icon>
                  <Icon icon="mdi:delete" />
                </template>
                删除
              </el-button>
            </div>
            <el-form-item label="接口" :prop="`handles.${index}.id`" :rules="handleRules.id">
              <el-select 
                v-model="handle.id" 
                placeholder="请选择接口" 
                class="w-full"
                :loading="nodeHandlesLoading"
              >
                <el-option
                  v-for="nodeHandle in nodeHandlesForSelect"
                  :key="nodeHandle.id"
                  :label="nodeHandle.label"
                  :value="nodeHandle.id"
                />
              </el-select>
            </el-form-item>
            <el-form-item label="类型" :prop="`handles.${index}.type`" :rules="handleRules.type">
              <el-select v-model="handle.type" placeholder="请选择接口类型" class="w-full">
                <el-option label="输出接口" value="source" />
                <el-option label="输入接口" value="target" />
              </el-select>
            </el-form-item>
            <el-form-item label="重新命名" :prop="`handles.${index}.relabel`">
              <el-input v-model="handle.relabel" placeholder="请输入重新命名（可选）" />
            </el-form-item>
            <el-form-item label="位置" :prop="`handles.${index}.position`" :rules="handleRules.position">
              <el-select v-model="handle.position" placeholder="请选择位置" class="w-full">
                <el-option label="left" value="left" />
                <el-option label="right" value="right" />
                <el-option label="top" value="top" />
                <el-option label="bottom" value="bottom" />
              </el-select>
            </el-form-item>
            <el-form-item label="自定义样式">
              <KeyValueEditor v-model="handle.custom_style" />
            </el-form-item>
          </div>
        </div>

        <!-- Inputs -->
        <div class="mb-6">
          <div class="flex items-center justify-between mb-4 pb-2 border-b border-gray-200">
            <h3 class="text-lg font-semibold text-gray-800">输入项配置</h3>
            <el-button type="primary" size="small" @click="addInput">
              <template #icon>
                <Icon icon="mdi:plus" />
              </template>
              添加输入项
            </el-button>
          </div>
          <div v-if="formData.inputs.length === 0" class="text-center py-8 text-gray-400">
            <p>暂无输入项配置，请点击上方按钮添加</p>
          </div>
          <div v-for="(input, index) in formData.inputs" :key="index" class="mb-4 p-4 border border-gray-200 rounded-lg bg-gray-50 hover:bg-gray-100 transition-colors">
            <div class="flex items-center justify-between mb-3">
              <span class="text-sm font-medium text-gray-700">输入项 #{{ index + 1 }}</span>
              <el-button type="danger" size="small" link @click="removeInput(index)">
                <template #icon>
                  <Icon icon="mdi:delete" />
                </template>
                删除
              </el-button>
            </div>
            <el-form-item label="输入项名称" :prop="`inputs.${index}.name`" :rules="inputRules.name">
              <el-input v-model="input.name" placeholder="请输入输入项名称，必须是英文字母开头，只能包含字母、数字和下划线" />
            </el-form-item>
            <el-form-item :label="`输入类型`" :prop="`inputs.${index}.type`" :rules="inputRules.type">
              <el-select v-model="input.type" placeholder="请选择输入类型" class="w-full">
                <el-option
                  v-for="inputType in inputTypes"
                  :key="inputType"
                  :label="inputType"
                  :value="inputType"
                />
              </el-select>
            </el-form-item>
            <el-form-item :label="`对齐位置`" :prop="`inputs.${index}.position`" :rules="inputRules.position">
              <el-select v-model="input.position" placeholder="请选择对齐位置" class="w-full">
                <el-option label="left" value="left" />
                <el-option label="right" value="right" />
                <el-option label="top" value="top" />
                <el-option label="bottom" value="bottom" />
                <el-option label="center" value="center" />
              </el-select>
            </el-form-item>
            <el-form-item :label="`输入标签`" :prop="`inputs.${index}.label`" :rules="inputRules.label">
              <el-input v-model="input.label" placeholder="请输入输入项标签" />
            </el-form-item>
            <el-form-item :label="`输入描述`" :prop="`inputs.${index}.description`">
              <el-input
                v-model="input.description"
                type="textarea"
                :rows="input.type === 'comment' ? 4 : 2"
                :placeholder="input.type === 'comment' ? '请输入要展示的说明文本（支持多行）' : '请输入输入项描述'"
              />
            </el-form-item>
            <el-form-item v-if="input.type !== 'comment'" :label="`是否必填`" :prop="`inputs.${index}.required`">
              <el-switch v-model="input.required" />
            </el-form-item>
            <el-form-item v-if="input.type !== 'comment'" :label="`默认值`" :prop="`inputs.${index}.default`">
              <KeyValueEditor
                v-if="input.type === 'key-value'"
                :model-value="normalizeDefaultValue(input.type, input.default)"
                :typed-values="input.custom_props?.typedValues ?? input.custom_props?.['typed-values'] ?? false"
                @update:model-value="input.default = $event"
              />
              <el-input v-else v-model="input.default" placeholder="请输入默认值" />
            </el-form-item>
            <el-form-item v-if="input.type === 'select'" label="选项">
              <TagInput
                v-model="input.options"
                placeholder="输入选项后按回车或点击添加"
                :show-count="true"
              />
            </el-form-item>
            <el-form-item label="自定义样式">
              <KeyValueEditor v-model="input.custom_style" />
            </el-form-item>
            <el-form-item label="自定义属性">
              <KeyValueEditor v-model="input.custom_props" />
            </el-form-item>
          </div>
        </div>
      </el-form>
      </div>

      <template #footer>
        <div class="flex justify-end gap-3">
          <el-button @click="dialogVisible = false">取消</el-button>
          <el-button
            v-if="hasPerm(nodeDialogMode === 'edit' ? PERM.operations.action.node.update : PERM.operations.action.node.create)"
            type="primary"
            @click="handleSubmit"
            :loading="submitting"
          >确定</el-button>
        </div>
      </template>
    </el-dialog>

    <!-- 节点详情弹窗 -->
    <el-dialog
      v-model="nodeDetailDialogVisible"
      title="节点详情"
      width="900px"
      class="node-detail-dialog"
      @close="nodeDetailData = null"
    >
      <div v-loading="nodeDetailLoading" class="min-h-50">
        <template v-if="nodeDetailData">
          <el-descriptions :column="2" border class="mb-4">
            <el-descriptions-item label="节点ID">{{ nodeDetailData.id }}</el-descriptions-item>
            <el-descriptions-item label="节点名称">{{ nodeDetailData.name }}</el-descriptions-item>
            <el-descriptions-item label="节点类型">{{ nodeDetailData.type }}</el-descriptions-item>
            <el-descriptions-item label="一级类型">{{ nodeDetailData.node_kind }}</el-descriptions-item>
            <el-descriptions-item label="定义来源">
              {{ nodeDetailData.definition_origin === 'backend_builtin' ? '系统内置' : nodeDetailData.definition_origin }}
            </el-descriptions-item>
            <el-descriptions-item label="版本">{{ nodeDetailData.version }}</el-descriptions-item>
            <el-descriptions-item label="描述" :span="2">{{ nodeDetailData.description || '-' }}</el-descriptions-item>
            <el-descriptions-item v-if="nodeDetailData.node_kind !== 'ordinary'" label="执行 Handler">
              {{ nodeDetailData.execution?.handler || '-' }}
            </el-descriptions-item>
            <el-descriptions-item v-if="nodeDetailData.node_kind === 'ordinary'" label="关联组件" :span="2">
              {{ Array.isArray(nodeDetailData.related_components) && nodeDetailData.related_components.length ? nodeDetailData.related_components.join(', ') : '-' }}
            </el-descriptions-item>
            <el-descriptions-item v-if="nodeDetailData.node_kind === 'ordinary'" label="组件超时" :span="2">
              <template v-if="nodeDetailData.related_components?.length">
                <span v-for="componentId in nodeDetailData.related_components" :key="componentId" class="mr-4">
                  {{ componentNameMap[componentId] || componentId }}：{{ nodeDetailData.component_timeouts?.[componentId] > 0 ? `${nodeDetailData.component_timeouts[componentId]} 秒` : '未限制' }}
                </span>
              </template>
              <span v-else>-</span>
            </el-descriptions-item>
          </el-descriptions>

          <el-divider content-position="left">接口配置 (handles)</el-divider>
          <div v-if="Array.isArray(nodeDetailData.handles) && nodeDetailData.handles.length" class="mb-4">
            <el-table :data="nodeDetailData.handles" border size="small" max-height="240" class="detail-table">
              <el-table-column prop="id" label="连接点 ID" min-width="120" show-overflow-tooltip />
              <el-table-column label="标签" min-width="100">
                <template #default="{ row }">
                  {{ row.relabel || row.label || row.handle_name || '-' }}
                </template>
              </el-table-column>
              <el-table-column prop="type" label="类型" width="80" align="center">
                <template #default="{ row }">
                  <el-tag :type="row.type === 'source' ? 'success' : 'info'" size="small">{{ row.type === 'source' ? '输出' : '输入' }}</el-tag>
                </template>
              </el-table-column>
              <el-table-column prop="position" label="位置" width="80" align="center" />
              <el-table-column label="数据类型" width="80" align="center">
                <template #default="{ row }">{{ row.data_type === 'reference' ? '引用' : row.data_type === 'value' ? '值' : (row.data_type || '-') }}</template>
              </el-table-column>
              <el-table-column label="颜色" width="90" align="center">
                <template #default="{ row }">
                  <span v-if="row.color" class="inline-flex items-center gap-1">
                    <span class="w-4 h-4 rounded border border-gray-300 shrink-0" :style="{ backgroundColor: row.color }" />
                    <span class="text-xs truncate max-w-13" :title="row.color">{{ row.color }}</span>
                  </span>
                  <span v-else>-</span>
                </template>
              </el-table-column>
              <el-table-column label="兼容接口" min-width="100">
                <template #default="{ row }">
                  {{ Array.isArray(row.other_compatible_interfaces) && row.other_compatible_interfaces.length ? row.other_compatible_interfaces.join(', ') : '-' }}
                </template>
              </el-table-column>
              <el-table-column v-if="hasAnyHandleCustomStyle(nodeDetailData.handles)" label="自定义样式" width="100">
                <template #default="{ row }">
                  <el-popover v-if="row.custom_style && Object.keys(row.custom_style).length" placement="left" width="220" trigger="hover">
                    <template #reference>
                      <el-button link type="primary" size="small">查看</el-button>
                    </template>
                    <pre class="text-xs m-0 p-2 bg-gray-50 rounded overflow-auto max-h-32">{{ formatJson(row.custom_style) }}</pre>
                  </el-popover>
                  <span v-else>-</span>
                </template>
              </el-table-column>
            </el-table>
          </div>
          <div v-else class="text-gray-500 text-sm py-2">暂无接口配置</div>

          <el-divider content-position="left">输入项配置 (inputs)</el-divider>
          <div v-if="Array.isArray(nodeDetailData.inputs) && nodeDetailData.inputs.length" class="mb-4">
            <el-table :data="nodeDetailData.inputs" border size="small" max-height="280" class="detail-table">
              <el-table-column label="ID/名称" min-width="100" show-overflow-tooltip>
                <template #default="{ row }">{{ row.id || row.name || '-' }}</template>
              </el-table-column>
              <el-table-column prop="label" label="标签" min-width="90" show-overflow-tooltip />
              <el-table-column prop="type" label="类型" width="90" align="center" />
              <el-table-column prop="position" label="位置" width="80" align="center" />
              <el-table-column label="必填" width="64" align="center">
                <template #default="{ row }">
                  <el-tag v-if="row.required" type="danger" size="small">是</el-tag>
                  <span v-else class="text-gray-400">否</span>
                </template>
              </el-table-column>
              <el-table-column label="默认值" min-width="80" show-overflow-tooltip>
                <template #default="{ row }">{{ row.default !== undefined && row.default !== '' ? String(row.default) : '-' }}</template>
              </el-table-column>
              <el-table-column prop="description" label="描述" min-width="100" show-overflow-tooltip />
              <el-table-column label="选项" width="70" align="center">
                <template #default="{ row }">
                  <el-popover v-if="Array.isArray(row.options) && row.options.length" placement="left" width="200" trigger="hover">
                    <template #reference>
                      <el-tag size="small">{{ row.options.length }} 项</el-tag>
                    </template>
                    <ul class="text-xs m-0 pl-4 space-y-1 max-h-32 overflow-auto">
                      <li v-for="(opt, i) in row.options" :key="i">{{ opt.label ?? opt.value ?? opt }}</li>
                    </ul>
                  </el-popover>
                  <span v-else>-</span>
                </template>
              </el-table-column>
              <el-table-column v-if="hasAnyInputExtra(nodeDetailData.inputs)" label="扩展" width="70" align="center">
                <template #default="{ row }">
                  <el-popover v-if="hasInputExtra(row)" placement="left" width="260" trigger="hover">
                    <template #reference>
                      <el-button link type="primary" size="small">查看</el-button>
                    </template>
                    <div class="text-xs space-y-2">
                      <div v-if="row.custom_style && Object.keys(row.custom_style).length">
                        <div class="font-medium text-gray-600">custom_style</div>
                        <pre class="m-0 p-2 bg-gray-50 rounded overflow-auto max-h-24">{{ formatJson(row.custom_style) }}</pre>
                      </div>
                      <div v-if="row.custom_props && Object.keys(row.custom_props).length">
                        <div class="font-medium text-gray-600">custom_props</div>
                        <pre class="m-0 p-2 bg-gray-50 rounded overflow-auto max-h-24">{{ formatJson(row.custom_props) }}</pre>
                      </div>
                    </div>
                  </el-popover>
                  <span v-else>-</span>
                </template>
              </el-table-column>
            </el-table>
          </div>
          <div v-else class="text-gray-500 text-sm py-2">暂无输入项配置</div>

          <el-divider content-position="left">默认配置 (default_configs)</el-divider>
          <div v-if="nodeDetailData.default_configs && Object.keys(nodeDetailData.default_configs).length" class="mb-2">
            <el-table
              :data="Object.entries(nodeDetailData.default_configs).map(([key, value]) => ({ key, value }))"
              border
              size="small"
              class="detail-table"
              max-height="260"
            >
              <el-table-column prop="key" label="配置键" min-width="140" show-overflow-tooltip />
              <el-table-column label="值类型" width="90" align="center">
                <template #default="{ row }">
                  {{ getValueType(row.value) }}
                </template>
              </el-table-column>
              <el-table-column label="值预览" min-width="220" show-overflow-tooltip>
                <template #default="{ row }">
                  {{ getValuePreview(row.value) }}
                </template>
              </el-table-column>
              <el-table-column label="详情" width="80" align="center">
                <template #default="{ row }">
                  <el-popover
                    v-if="isComplexValue(row.value)"
                    placement="left"
                    width="280"
                    trigger="hover"
                  >
                    <template #reference>
                      <el-button link type="primary" size="small">查看</el-button>
                    </template>
                    <pre class="m-0 p-2 bg-gray-50 rounded text-xs max-h-60 overflow-auto">
{{ formatJson(row.value) }}
                    </pre>
                  </el-popover>
                  <span v-else>-</span>
                </template>
              </el-table-column>
            </el-table>
          </div>
          <div v-else class="text-gray-500 text-sm py-3 px-1">暂无默认配置</div>

          <el-divider content-position="left">节点预览</el-divider>
          <div class="flex justify-center py-4">
            <component
              v-if="nodePreviewData"
              :is="nodePreviewComponent"
              :id="`preview-${nodeDetailData.id}`"
              :data="nodePreviewData"
              :show-handle="false"
              :disabled="true"
            />
            <span v-else class="text-gray-400 text-sm">暂无预览</span>
          </div>
        </template>
      </div>
    </el-dialog>

    <!-- 新增节点接口弹窗 -->
    <el-dialog
      v-model="handleDialogVisible"
      title="新增节点接口"
      width="600px"
      :close-on-click-modal="false"
      @open="handleHandleDialogOpen"
      @close="handleHandleDialogClose"
    >
      <el-form
        ref="handleFormRef"
        :model="handleFormData"
        :rules="handleFormRules"
        label-width="120px"
      >
        <el-form-item label="接口名称" prop="handle_name">
          <el-input 
            v-model="handleFormData.handle_name" 
            placeholder="请输入接口名称，必须是英文字母开头，只能包含字母、数字和下划线" 
          />
        </el-form-item>
        <el-form-item label="接口类型" prop="type">
          <el-select v-model="handleFormData.type" placeholder="请选择接口类型" class="w-full">
            <el-option label="值类型" value="value" />
            <el-option label="引用类型" value="reference" />
          </el-select>
        </el-form-item>
        <el-form-item label="标签" prop="label">
          <el-input v-model="handleFormData.label" placeholder="请输入标签" />
        </el-form-item>
        <el-form-item label="颜色">
          <el-color-picker 
            v-model="handleFormData.color" 
            format="hex"
            :predefine="[
              '#409EFF',
              '#67C23A',
              '#E6A23C',
              '#F56C6C',
              '#909399'
            ]"
          />
        </el-form-item>
        <el-form-item label="其他兼容接口">
          <el-select
            v-model="handleFormData.other_compatible_interfaces"
            multiple
            placeholder="请选择其他兼容接口"
            class="w-full"
            :loading="allNodeHandlesLoading"
            clearable
          >
            <el-option
              v-for="handle in allNodeHandles"
              :key="handle.id"
              :label="handle.label"
              :value="handle.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="自定义样式">
          <KeyValueEditor v-model="handleFormData.custom_style" />
        </el-form-item>
      </el-form>

      <template #footer>
        <div class="flex justify-end gap-3">
          <el-button @click="handleDialogVisible = false">取消</el-button>
          <el-button v-if="hasPerm(PERM.operations.action.config.create)" type="primary" @click="handleSubmitHandle" :loading="handleSubmitting">确定</el-button>
        </div>
      </template>
    </el-dialog>

    <!-- 新增/编辑采集账号弹窗 -->
    <el-dialog
      v-model="accountDialogVisible"
      :title="accountDialogMode === 'edit' ? '编辑采集账号' : '新增采集账号'"
      width="640px"
      :close-on-click-modal="false"
      @open="handleAccountDialogOpen"
      @closed="handleAccountDialogClosed"
    >
      <div v-loading="accountFormLoading" :element-loading-text="'加载中...'" class="min-h-30">
        <el-form
          v-show="!accountFormLoading"
          ref="accountFormRef"
          :model="accountFormData"
          :rules="accountFormRules"
          label-width="100px"
          class="pr-2"
        >
          <el-form-item label="平台" prop="platform_id">
            <el-select
              v-model="accountFormData.platform_id"
              placeholder="请选择平台"
              class="w-full"
              :loading="platformOptionsLoading"
              filterable
            >
              <el-option
                v-for="p in platformOptions"
                :key="p.id"
                :label="p.name"
                :value="p.id"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="账号别名" prop="account_name">
            <el-input v-model="accountFormData.account_name" placeholder="内部展示用的账号别名" />
          </el-form-item>
          <el-alert v-if="interactiveAccount" title="保存账号后，在详情中登录平台并配置目标授权。" type="info" :closable="false" class="mb-4" />
          <template v-else>
            <el-form-item label="用户名">
              <el-input v-model="accountFormData.credentials.username" placeholder="选填" />
            </el-form-item>
            <el-form-item label="密码">
              <el-input v-model="accountFormData.credentials.password" type="password" autocomplete="new-password" placeholder="留空保留原密码" show-password />
            </el-form-item>
            <el-form-item label="手机号">
              <el-input v-model="accountFormData.credentials.phone" placeholder="选填" />
            </el-form-item>
            <el-form-item label="邮箱">
              <el-input v-model="accountFormData.credentials.email" placeholder="选填" />
            </el-form-item>
          </template>
          <el-form-item label="受管代理 ID">
            <el-input v-model.trim="accountFormData.environment.proxy" maxlength="128" placeholder="选填，仅填代理 ID" />
          </el-form-item>
          <el-form-item label="频率策略">
            <el-select v-model="accountFormData.rate_limit.strategy" placeholder="选填" class="w-full">
              <el-option label="不限制" value="none" />
              <el-option label="每分钟" value="minutely" />
              <el-option label="每小时" value="hourly" />
              <el-option label="每天" value="daily" />
            </el-select>
          </el-form-item>
          <el-form-item v-if="accountFormData.rate_limit.strategy && accountFormData.rate_limit.strategy !== 'none'" label="最大请求数">
            <el-input-number v-model="accountFormData.rate_limit.max_requests" :min="1" :precision="0" class="w-full" />
          </el-form-item>
          <el-form-item label="冷却秒数">
            <el-input-number v-model="accountFormData.rate_limit.cooldown_seconds" :min="0" :max="604800" :precision="0" class="w-full" />
          </el-form-item>
        </el-form>
      </div>
      <template #footer>
        <div class="flex justify-end gap-3">
          <el-button @click="accountDialogVisible = false">取消</el-button>
          <el-button
            v-if="hasPerm(accountDialogMode === 'edit' ? PERM.operations.action.account.update : PERM.operations.action.account.create)"
            type="primary"
            @click="handleSubmitAccount"
            :disabled="accountFormLoading"
            :loading="accountSubmitting"
          >确定</el-button>
        </div>
      </template>
    </el-dialog>

    <!-- 采集账号详情弹窗 -->
    <el-dialog
      v-model="accountDetailDialogVisible"
      :title="accountDetailData?.account_name || '采集账号详情'"
      width="680px"
      :close-on-click-modal="!accountEditing"
      @close="accountDetailData = null; accountEditing = false; detailRequest++"
    >
      <div v-loading="accountDetailLoading" class="min-h-50">
        <template v-if="accountDetailData">
          <AccountOperations :key="accountDetailData.id" :account="accountDetailData"
            :platform-name="getPlatformName(accountDetailData.platform_id)"
            @editing="accountEditing = $event" @changed="refreshAccountDetail" />
          <el-descriptions v-if="!accountEditing" :column="1" border>
            <el-descriptions-item label="账号ID">{{ accountDetailData.id }}</el-descriptions-item>
            <el-descriptions-item label="平台">{{ getPlatformName(accountDetailData.platform_id) }}</el-descriptions-item>
            <el-descriptions-item label="平台状态">
              <el-tag :type="getAccountStatusTagType(accountDetailData.status)" size="small">
                {{ getAccountStatusText(accountDetailData.status) }}
              </el-tag>
            </el-descriptions-item>
            <el-descriptions-item label="创建时间">{{ formatDateTime(accountDetailData.created_at, { defaultValue: '-' }) }}</el-descriptions-item>
            <el-descriptions-item label="更新时间">{{ formatDateTime(accountDetailData.updated_at, { defaultValue: '-' }) }}</el-descriptions-item>
          </el-descriptions>
          <template v-if="!accountEditing && (accountDetailData.credentials?.username || accountDetailData.credentials?.phone || accountDetailData.credentials?.email)">
            <el-divider content-position="left">登录凭证</el-divider>
            <el-descriptions :column="1" border>
              <el-descriptions-item v-if="accountDetailData.credentials.username" label="用户名">{{ accountDetailData.credentials.username }}</el-descriptions-item>
              <el-descriptions-item v-if="accountDetailData.credentials.phone" label="手机号">{{ accountDetailData.credentials.phone }}</el-descriptions-item>
              <el-descriptions-item v-if="accountDetailData.credentials.email" label="邮箱">{{ accountDetailData.credentials.email }}</el-descriptions-item>
            </el-descriptions>
          </template>
        </template>
      </div>
    </el-dialog>

</template>

<script setup>
import { ref, computed, nextTick, onMounted, onDeactivated, watch } from 'vue'
import { useRoute } from 'vue-router'
import AccountOperations from '@/components/action/accounts/AccountOperations.vue'
import { accountDraft, accountPayload, impactSummary, loginStates } from '@/utils/action/collectionAccount'
import { Icon } from '@iconify/vue'
import ConfigCenterLayout from '@/components/layout/ConfigCenterLayout.vue'
import { findNavItemByKey } from '@/utils/configCenterNav'
import TagInput from '@/components/action/nodes/components/TagInput.vue'
import KeyValueEditor from '@/components/action/nodes/components/KeyValueEditor.vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { actionApi } from '@/api/action'
import { platformApi } from '@/api/platform'
import { getPaginatedData } from '@/utils/request'
import { INPUT_TYPES, formatDateTime, formatJson, getValueType, getValuePreview, isComplexValue, filterByKeyword, getDefaultData, ACTION_STATUS } from '@/utils/action'
import { normalizeDefaultValue } from '@/utils/action/node'
import GenericNode from '@/components/action/nodes/GenericNode.vue'
import SubflowNode from '@/components/action/nodes/SubflowNode.vue'
import EncapsulatedNodeManager from '@/components/action/EncapsulatedNodeManager.vue'
import UnsupportedNativeNode from '@/components/action/nodes/UnsupportedNativeNode.vue'
import { resolveNativeNodeRenderer } from '@/components/action/nodes/nativeNodeRendererRegistry'
import { PERM } from '@/utils/permissions'
import { hasPerm } from '@/utils/permissionKit'
import { useMobileViewport } from '@/composables/useMobileViewport'
import MobileActionResources from '@/components/action/mobile/resources/MobileActionResources.vue'

const { isMobile } = useMobileViewport()
const route = useRoute()
const mobileResources = ref(null)
const mobileResourceOverlayOpen = ref(false)
const mobileResourceRevision = ref(0)

const activeTab = ref('nodes')
const searchKeyword = ref('')
const loading = ref(false)
const expandedTabKeys = ref(['nodes'])

const statistics = ref({
  node_count: 0,
  base_component_count: 0,
  handle_count: 0,
  proxy_count: 0,
  account_count: 0,
  corpus_count: 0
})
const statisticsReady = ref(false)

const dialogVisible = ref(false)
const nodeDialogMode = ref('create')
const currentNodeId = ref(null)
const nodeFormLoading = ref(false)
const nodeDetailDialogVisible = ref(false)
const nodeDetailLoading = ref(false)
const nodeDetailData = ref(null)
const formRef = ref(null)
const submitting = ref(false)
const componentsLoading = ref(false)
const componentListForSelect = ref([])
const componentNameMap = computed(() => Object.fromEntries(
  componentListForSelect.value.map(component => [component.id, component.name])
))
const nodeHandlesForSelect = ref([])
const nodeTypeOptions = ref([])
const nodeTypeOptionsLoading = ref(false)
const nodeHandlesLoading = ref(false)

const pagination = ref({
  page: 1,
  pageSize: 10,
  total: 0,
  totalPages: 0
})

const actionTabPermissions = {
  nodes: PERM.pages.action.resource.nodes,
  encapsulatedNodes: PERM.pages.action.resource.encapsulatedNodes,
  baseComponents: PERM.pages.action.resource.components,
  nodeHandles: PERM.pages.action.resource.handles,
  proxy: PERM.pages.action.resource.proxy,
  accounts: PERM.pages.action.resource.accounts,
  corpus: PERM.pages.action.resource.corpus
}

const actionTabReadPermissions = {
  nodes: PERM.operations.action.node.read,
  encapsulatedNodes: PERM.operations.action.node.read,
  baseComponents: PERM.operations.action.node.read,
  nodeHandles: PERM.operations.action.config.read,
  accounts: PERM.operations.action.account.listRead
}

const actionTabCreatePermissions = {
  nodes: PERM.operations.action.node.create,
  nodeHandles: PERM.operations.action.config.create,
  accounts: PERM.operations.action.account.create
}

const baseResourceTabs = [
  { key: 'nodes', label: '行动节点', icon: 'mdi:chart-tree', children: [
    { key: 'encapsulatedNodes', label: '封装节点', icon: 'mdi:package-variant-closed' },
    { key: 'baseComponents', label: '基础组件', icon: 'mdi:cog' },
    { key: 'nodeHandles', label: '节点接口配置', icon: 'mdi:link-variant' }
  ]},
  { key: 'proxy', label: '代理网络', icon: 'mdi:server-network' },
  { key: 'accounts', label: '采集账号', icon: 'mdi:account-key', children: [
    { key: 'corpus', label: '语料库', icon: 'mdi:database' }
  ]}
]

const resourceTabs = computed(() => baseResourceTabs
  .filter(item => hasPerm(actionTabPermissions[item.key].visible))
  .map(item => ({
    ...item,
    disabled: !hasPerm(actionTabPermissions[item.key].access)
      || (actionTabReadPermissions[item.key] && !hasPerm(actionTabReadPermissions[item.key])),
    children: item.children
      ?.filter(child => hasPerm(actionTabPermissions[child.key].visible))
      .map(child => ({
        ...child,
        disabled: !hasPerm(actionTabPermissions[child.key].access)
          || (actionTabReadPermissions[child.key] && !hasPerm(actionTabReadPermissions[child.key]))
      }))
  })))

const canCreateActiveTab = computed(() => {
  const code = actionTabCreatePermissions[activeTab.value]
  return typeof code === 'string' && hasPerm(code)
})

const currentTabMeta = computed(() => findNavItemByKey(resourceTabs.value, activeTab.value))
const currentTabIcon = computed(() => currentTabMeta.value?.icon || 'mdi:help')
const currentTabLabel = computed(() => currentTabMeta.value?.label || '')

const nodeList = ref([])

const componentList = ref([])

const handleList = ref([])
const handlePagination = ref({
  page: 1,
  pageSize: 10,
  total: 0,
  totalPages: 0
})
const accountList = ref([])
const accountPagination = ref({
  page: 1,
  pageSize: 10,
  total: 0,
  totalPages: 0
})
const accountFilterPlatformId = ref('')
const platformOptions = ref([])
const platformOptionsLoading = ref(false)
const accountDialogVisible = ref(false)
const accountDialogMode = ref('create')
const currentAccountId = ref(null)
const accountFormRef = ref(null)
const accountFormLoading = ref(false)
const accountSubmitting = ref(false)
const accountFormData = ref(accountDraft())
const accountProviders = ref([])
const interactiveAccount = computed(() => accountProviders.value.some(item => item.platform_id === accountFormData.value.platform_id))
const accountEditing = ref(false)
let detailRequest = 0
const accountFormRules = {
  platform_id: [{ required: true, message: '请选择平台', trigger: 'change' }],
  account_name: [{ required: true, message: '请输入账号别名', trigger: 'blur' }]
}
const accountDetailDialogVisible = ref(false)
const accountDetailLoading = ref(false)
const accountDetailData = ref(null)
const handleDialogVisible = ref(false)
const handleFormRef = ref(null)
const handleSubmitting = ref(false)
const allNodeHandles = ref([])
const allNodeHandlesLoading = ref(false)
const handleFormData = ref({
  handle_name: '',
  type: '',
  label: '',
  color: '#409EFF',
  custom_style: {},
  other_compatible_interfaces: []
})

const inputTypes = INPUT_TYPES

const validateName = (rule, value, callback) => {
  if (!value) {
    callback(new Error('请输入名称'))
  } else if (!/^[a-zA-Z][a-zA-Z0-9_]*$/.test(value)) {
    callback(new Error('名称必须以英文字母开头，只能包含字母、数字和下划线'))
  } else {
    callback()
  }
}

const formData = ref({
  name: '',
  description: '',
  type: '',
  version: '1.0.0',
  related_components: [],
  component_timeouts: {},
  default_configs: {},
  handles: [],
  inputs: []
})

watch(
  () => formData.value.related_components,
  componentIds => {
    const selected = new Set(componentIds || [])
    for (const componentId of selected) {
      if (formData.value.component_timeouts[componentId] === undefined) {
        formData.value.component_timeouts[componentId] = 0
      }
    }
    for (const componentId of Object.keys(formData.value.component_timeouts)) {
      if (!selected.has(componentId)) {
        delete formData.value.component_timeouts[componentId]
      }
    }
  },
  { deep: true }
)

const formRules = {
  name: [
    { required: true, message: '请输入节点名称', trigger: 'blur' }
  ],
  type: [
    { required: true, message: '请选择节点类型', trigger: 'change' }
  ],
  version: [
    { required: true, message: '请输入版本号', trigger: 'blur' }
  ],
  related_components: [
    { 
      required: true, 
      validator: (rule, value, callback) => {
        if (!value || value.length === 0) {
          callback(new Error('请至少选择一个关联组件'))
        } else {
          callback()
        }
      },
      trigger: 'change' 
    }
  ]
}

const handleRules = {
  id: [
    { required: true, message: '请选择接口', trigger: 'change' }
  ],
  type: [
    { required: true, message: '请选择接口类型', trigger: 'change' }
  ],
  position: [
    { required: true, message: '请选择接口位置', trigger: 'change' }
  ]
}

const inputRules = {
  name: [
    { required: true, validator: validateName, trigger: 'blur' }
  ],
  type: [
    { required: true, message: '请选择输入类型', trigger: 'change' }
  ],
  position: [
    { required: true, message: '请选择对齐位置', trigger: 'change' }
  ],
  label: [
    { required: true, message: '请输入输入项标签', trigger: 'blur' }
  ]
}

const handleFormRules = {
  handle_name: [
    { required: true, validator: validateName, trigger: 'blur' }
  ],
  type: [
    { required: true, message: '请选择接口类型', trigger: 'change' }
  ],
  label: [
    { required: true, message: '请输入标签', trigger: 'blur' }
  ]
}

const filteredNodeList = computed(() => filterByKeyword(
  nodeList.value.filter(node => node.node_kind !== 'encapsulated'),
  ['name', 'description', 'id', 'type', 'node_kind', 'definition_origin'],
  searchKeyword.value
))
const filteredComponentList = computed(() => filterByKeyword(componentList.value, ['name', 'description', 'id', 'status'], searchKeyword.value))
const filteredHandleList = computed(() => filterByKeyword(handleList.value, ['handle_name', 'type', 'label', 'id'], searchKeyword.value))
const filteredAccountList = computed(() => filterByKeyword(accountList.value, ['account_name', 'id'], searchKeyword.value))

const nodePreviewData = computed(() => {
  if (!nodeDetailData.value) return null
  return getDefaultData(nodeDetailData.value)
})
const nodePreviewComponent = computed(() => {
  if (nodeDetailData.value?.node_kind === 'encapsulated') return SubflowNode
  if (nodeDetailData.value?.node_kind === 'backend_native') {
    return resolveNativeNodeRenderer(nodeDetailData.value) || UnsupportedNativeNode
  }
  return GenericNode
})

const getResourceCount = (tabKey) => {
  const countMap = {
    'nodes': statistics.value.node_count,
    'baseComponents': statistics.value.base_component_count,
    'nodeHandles': statistics.value.handle_count,
    'proxy': statistics.value.proxy_count,
    'accounts': statistics.value.account_count,
    'corpus': statistics.value.corpus_count
  }
  if (isMobile.value && (!statisticsReady.value || !Number.isFinite(countMap[tabKey]) || countMap[tabKey] < 0)) return -1
  return countMap[tabKey] || 0
}

const hasAnyHandleCustomStyle = (handles) => {
  return Array.isArray(handles) && handles.some(h => h && h.custom_style && Object.keys(h.custom_style).length > 0)
}

const hasAnyInputExtra = (inputs) => {
  return Array.isArray(inputs) && inputs.some(inp => hasInputExtra(inp))
}

const hasInputExtra = (row) => {
  if (!row) return false
  const hasStyle = row.custom_style && Object.keys(row.custom_style).length > 0
  const hasProps = row.custom_props && Object.keys(row.custom_props).length > 0
  return hasStyle || hasProps
}

// 节点类型样式配置
const NODE_TYPE_STYLES = {
  'construct': { bg: 'bg-blue-100!', color: 'bg-blue-500!', tag: 'bg-blue-100! text-blue-700!' },
  'crawler': { bg: 'bg-green-100!', color: 'bg-green-500!', tag: 'bg-green-100! text-green-700!' },
  'storage': { bg: 'bg-purple-100!', color: 'bg-purple-500!', tag: 'bg-purple-100! text-purple-700!' },
  'middleware': { bg: 'bg-orange-100!', color: 'bg-orange-500!', tag: 'bg-orange-100! text-orange-700!' },
  'processor': { bg: 'bg-red-100!', color: 'bg-red-500!', tag: 'bg-red-100 text-red-700' },
  'logic': { bg: 'bg-indigo-100!', color: 'bg-indigo-500!', tag: 'bg-indigo-100! text-indigo-700!' },
  'simple_operation': { bg: 'bg-yellow-100!', color: 'bg-yellow-500!', tag: 'bg-yellow-100! text-yellow-700!' },
  'output': { bg: 'bg-teal-100!', color: 'bg-teal-500!', tag: 'bg-teal-100! text-teal-700!' },
  'input': { bg: 'bg-pink-100!', color: 'bg-pink-500!', tag: 'bg-pink-100! text-pink-700!' },
  'debug': { bg: 'bg-slate-100!', color: 'bg-slate-500!', tag: 'bg-slate-100! text-slate-700!' }
}

// 默认节点样式
const DEFAULT_NODE_STYLES = {
  bg: 'bg-gray-100',
  color: 'bg-gray-400',
  tag: 'bg-gray-100! text-gray-700!'
}

// 通用的节点样式获取函数
const getNodeStyle = (node, styleKey) => {
  if (!node || !node.type) return DEFAULT_NODE_STYLES[styleKey]
  return NODE_TYPE_STYLES[node.type]?.[styleKey] || DEFAULT_NODE_STYLES[styleKey]
}

// 保留向后兼容的简化函数
const getNodeColorClass = (node) => getNodeStyle(node, 'color')
const getNodeBgClass = (node) => getNodeStyle(node, 'bg')
const getNodeTagClass = (node) => getNodeStyle(node, 'tag')

const handleAdd = (tabKey) => {
  if (tabKey === 'baseComponents') {
    ElMessage.warning('基础组件不能通过此方式新增')
    return
  }
  if (tabKey === 'nodes') {
    nodeDialogMode.value = 'create'
    currentNodeId.value = null
    dialogVisible.value = true
  } else if (tabKey === 'nodeHandles') {
    handleDialogVisible.value = true
  } else if (tabKey === 'accounts') {
    accountDialogMode.value = 'create'
    currentAccountId.value = null
    accountDialogVisible.value = true
  } else if (tabKey === 'corpus') {
    ElMessage.info('语料库管理功能开发中')
  } else {
    ElMessage.info(`新增${tabKey}功能开发中`)
  }
}

const handleDialogOpen = async () => {
  if (nodeDialogMode.value === 'edit' && currentNodeId.value) {
    nodeFormLoading.value = true
  }
  await Promise.all([
    fetchComponentsForSelect(),
    fetchNodeHandlesForSelect(),
    fetchNodeTypeFilter()
  ])
  if (nodeDialogMode.value === 'edit' && currentNodeId.value) {
    await loadNodeForEdit()
    nodeFormLoading.value = false
  } else {
    resetForm()
  }
}

const handleDialogClosed = () => {
  nodeDialogMode.value = 'create'
  currentNodeId.value = null
  nodeFormLoading.value = false
  resetForm()
}

const resetForm = () => {
  formData.value = {
    name: '',
    description: '',
    type: '',
    version: '1.0.0',
    related_components: [],
    component_timeouts: {},
    default_configs: {},
    handles: [],
    inputs: []
  }
  if (formRef.value) {
    formRef.value.clearValidate()
  }
}

const loadNodeForEdit = async () => {
  if (!currentNodeId.value) return
  try {
    const response = await actionApi.getNodeDetail(currentNodeId.value)
    if (response.code !== 0 || !response.data) {
      ElMessage.error(response.message || '获取节点详情失败')
      dialogVisible.value = false
      nodeFormLoading.value = false
      return
    }
    const d = response.data
    formData.value = {
      name: d.name || '',
      description: d.description || '',
      type: d.type || '',
      version: d.version || '1.0.0',
      related_components: Array.isArray(d.related_components) ? [...d.related_components] : [],
      component_timeouts: d.component_timeouts && typeof d.component_timeouts === 'object'
        ? { ...d.component_timeouts }
        : {},
      default_configs: d.default_configs && typeof d.default_configs === 'object' ? { ...d.default_configs } : {},
      handles: (d.handles || []).map(h => ({
        id: h.id || '',
        type: h.type || '',
        relabel: h.relabel || '',
        position: h.position || '',
        custom_style: h.custom_style && typeof h.custom_style === 'object' ? { ...h.custom_style } : {}
      })),
      inputs: (d.inputs || []).map(i => ({
        name: i.name || '',
        type: i.type || '',
        position: i.position || 'center',
        label: i.label || '',
        description: i.description || '',
        required: !!i.required,
        default: i.type === 'key-value'
          ? normalizeDefaultValue(i.type, i.default)
          : (i.default !== undefined && i.default !== null ? String(i.default) : ''),
        options: Array.isArray(i.options) ? [...i.options] : [],
        custom_style: i.custom_style && typeof i.custom_style === 'object' ? { ...i.custom_style } : {},
        custom_props: i.custom_props && typeof i.custom_props === 'object' ? { ...i.custom_props } : {}
      }))
    }
    if (formRef.value) {
      formRef.value.clearValidate()
    }
  } catch (error) {
    ElMessage.error(error?.message || '节点不存在或已删除')
    dialogVisible.value = false
    nodeFormLoading.value = false
  }
}

const fetchNodeHandlesForSelect = async () => {
  nodeHandlesLoading.value = true
  try {
    const response = await actionApi.getAllNodeHandles()
    if (response.code === 0) {
      nodeHandlesForSelect.value = response.data || []
    } else {
      ElMessage.error(`获取节点接口列表失败: ${response.message}`)
      nodeHandlesForSelect.value = []
    }
  } catch (error) {
    ElMessage.error('获取节点接口列表失败')
    nodeHandlesForSelect.value = []
  } finally {
    nodeHandlesLoading.value = false
  }
}

const fetchNodeTypeFilter = async () => {
  nodeTypeOptionsLoading.value = true
  try {
    const response = await actionApi.getNodeTypeFilter()
    if (response.code === 0 && Array.isArray(response.data)) {
      nodeTypeOptions.value = response.data.map(item => {
        const entry = Object.entries(item)[0]
        return entry ? { label: entry[0], value: entry[1] } : null
      }).filter(Boolean)
    } else {
      ElMessage.error(response.message || '获取节点类型列表失败')
      nodeTypeOptions.value = []
    }
  } catch (error) {
    ElMessage.error('获取节点类型列表失败')
    nodeTypeOptions.value = []
  } finally {
    nodeTypeOptionsLoading.value = false
  }
}

const fetchComponentsForSelect = async () => {
  componentsLoading.value = true
  try {
    const result = await getPaginatedData(
      actionApi.getBaseComponents,
      {
        page: 1,
        page_size: 20
      }
    )
    componentListForSelect.value = result.items || []
  } catch (error) {
    ElMessage.error('获取基础组件列表失败')
    componentListForSelect.value = []
  } finally {
    componentsLoading.value = false
  }
}

const addHandle = () => {
  formData.value.handles.push({
    id: '',
    type: '',
    relabel: '',
    position: '',
    custom_style: {}
  })
}

const removeHandle = (index) => {
  formData.value.handles.splice(index, 1)
}

const addInput = () => {
  formData.value.inputs.push({
    name: '',
    type: '',
    position: 'center',
    label: '',
    description: '',
    required: false,
    default: '',
    options: [],
    custom_style: {},
    custom_props: {}
  })
}

const removeInput = (index) => {
  formData.value.inputs.splice(index, 1)
}

const handleSubmit = async () => {
  const required = nodeDialogMode.value === 'edit'
    ? PERM.operations.action.node.update
    : PERM.operations.action.node.create
  if (!hasPerm(required)) {
    ElMessage.warning('暂无操作权限')
    return
  }
  if (!formRef.value) return
  
  try {
    await formRef.value.validate()
    
    submitting.value = true
    
    const submitData = {
      name: formData.value.name,
      description: formData.value.description || '',
      type: formData.value.type,
      version: formData.value.version,
      related_components: formData.value.related_components || [],
      component_timeouts: Object.fromEntries(
        (formData.value.related_components || []).map(componentId => [
          componentId,
          Number(formData.value.component_timeouts?.[componentId]) || 0
        ])
      ),
      default_configs: formData.value.default_configs || {},
      handles: formData.value.handles.map(handle => {
        const handleData = {
          id: handle.id,
          type: handle.type,
          position: handle.position
        }
        if (handle.relabel && handle.relabel.trim()) {
          handleData.relabel = handle.relabel.trim()
        }
        if (handle.custom_style && Object.keys(handle.custom_style).length > 0) {
          handleData.custom_style = handle.custom_style
        }
        return handleData
      }),
      inputs: formData.value.inputs.map(input => {
        const inputData = {
          name: input.name,
          type: input.type,
          position: input.position,
          label: input.label,
          description: input.description || '',
          required: input.type === 'comment' ? false : (input.required || false),
          default: input.type === 'key-value'
            ? normalizeDefaultValue(input.type, input.default)
            : (input.type === 'comment' ? '' : (input.default || '')),
          custom_style: input.custom_style || {},
          custom_props: input.custom_props || {}
        }
        if (input.type === 'select' && input.options && input.options.length > 0) {
          inputData.options = input.options
        }
        return inputData
      })
    }
    
    const response = nodeDialogMode.value === 'edit'
      ? await actionApi.updateNode(currentNodeId.value, submitData)
      : await actionApi.createNode(submitData)
    
    if (response.code === 0) {
      ElMessage.success(nodeDialogMode.value === 'edit' ? '更新行动节点成功' : '新增行动节点成功')
      dialogVisible.value = false
      await fetchNodeList()
      await fetchStatistics()
    } else {
      ElMessage.error((nodeDialogMode.value === 'edit' ? '更新' : '新增') + `行动节点失败: ${response.message}`)
    }
  } catch (error) {
    ElMessage.error((nodeDialogMode.value === 'edit' ? '更新' : '新增') + `行动节点失败: ${error?.message || '节点不存在或已删除'}`)
  } finally {
    submitting.value = false
  } 
}

// 查看节点/组件详情
const handleView = async (item) => {
  const isNode = item.handles !== undefined
  if (isNode) {
    if (!item?.id) return
    nodeDetailDialogVisible.value = true
    nodeDetailData.value = null
    nodeDetailLoading.value = true
    try {
      const response = await actionApi.getNodeDetail(item.id)
      if (response.code === 0 && response.data) {
        nodeDetailData.value = response.data
      } else {
        ElMessage.error(response.message || '获取节点详情失败')
        nodeDetailDialogVisible.value = false
      }
    } catch (error) {
      ElMessage.error(error?.message || '节点不存在或已删除')
      nodeDetailDialogVisible.value = false
    } finally {
      nodeDetailLoading.value = false
    }
  } else {
    componentDetail.value = item
  }
}

// 编辑节点/组件
const handleEdit = (item) => {
  const isNode = item.handles !== undefined
  if (isNode && item?.id) {
    nodeDialogMode.value = 'edit'
    currentNodeId.value = item.id
    dialogVisible.value = true
  } else {
    ElMessage.info(`编辑组件: ${item?.name}`)
  }
}

const handleDelete = (item) => {
  const isNode = item.handles !== undefined
  const itemType = isNode ? '节点' : '组件'
  ElMessageBox.confirm(
    `确定要删除${itemType}"${item.name}"吗？`,
    '确认删除',
    {
      confirmButtonText: '确定删除',
      cancelButtonText: '取消',
      type: 'warning'
    }
  )
    .then(async () => {
      if (isNode) {
        try {
          await actionApi.deleteNode(item.id)
          ElMessage.success(`已删除${itemType}: ${item.name}`)
          await fetchNodeList()
          await fetchStatistics()
        } catch (error) {
          ElMessage.error(error?.message || '删除失败，节点不存在或已删除')
        }
      } else {
        ElMessage.success(`已删除${itemType}: ${item.name}`)
      }
    })
    .catch(() => {
      ElMessage.info('已取消删除')
    })
}

const handleToggleNativeNode = async (node) => {
  const nextEnabled = !node.enabled
  try {
    await ElMessageBox.confirm(
      nextEnabled
        ? `启用“${node.name}”后可在新蓝图中使用。`
        : `禁用“${node.name}”后将从节点面板隐藏，且不能启动新的相关行动；在途行动不受影响。`,
      nextEnabled ? '确认启用' : '确认禁用',
      {
        confirmButtonText: nextEnabled ? '启用' : '禁用',
        cancelButtonText: '取消',
        type: nextEnabled ? 'success' : 'warning'
      }
    )
    const response = await actionApi.setNativeNodeEnabled(node.id, nextEnabled)
    if (response.code !== 0) {
      ElMessage.error(response.message || '修改节点启用状态失败')
      return
    }
    ElMessage.success(nextEnabled ? '节点已启用' : '节点已禁用')
    await fetchNodeList()
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') {
      ElMessage.error(error?.message || '修改节点启用状态失败')
    }
  }
}

// 组件状态配置
const COMPONENT_STATUS_CONFIG = {
  'finished': {
    text: '成功',
    tagType: 'success',
    icon: 'mdi:check-circle',
    iconClass: 'text-green-600',
    bgClass: 'bg-green-100'
  },
  [ACTION_STATUS.RUNNING]: {
    text: '运行中',
    tagType: 'primary',
    icon: 'mdi:loading',
    iconClass: 'text-blue-600',
    bgClass: 'bg-blue-100'
  },
  'error': {
    text: '失败',
    tagType: 'danger',
    icon: 'mdi:alert-circle',
    iconClass: 'text-red-600',
    bgClass: 'bg-red-100'
  },
  [ACTION_STATUS.UNKNOWN]: {
    text: '未知',
    tagType: 'info',
    icon: 'mdi:clock-outline',
    iconClass: 'text-gray-600',
    bgClass: 'bg-gray-100'
  }
}

// 默认组件状态配置
const DEFAULT_COMPONENT_STATUS = {
  text: '',
  tagType: '',
  icon: 'mdi:help-circle',
  iconClass: 'text-gray-600',
  bgClass: 'bg-gray-100'
}

// 通用的组件状态获取函数
const getComponentStatusConfig = (status, configKey) => {
  const config = COMPONENT_STATUS_CONFIG[status] || DEFAULT_COMPONENT_STATUS
  return configKey ? config[configKey] : config
}

// 保留向后兼容的简化函数
const getComponentStatusText = (status) => getComponentStatusConfig(status, 'text') || status
const getComponentStatusTagType = (status) => getComponentStatusConfig(status, 'tagType')
const getComponentStatusIcon = (status) => getComponentStatusConfig(status, 'icon')
const getComponentStatusIconClass = (status) => getComponentStatusConfig(status, 'iconClass')
const getComponentStatusBgClass = (status) => getComponentStatusConfig(status, 'bgClass')


const ACCOUNT_STATUS_CONFIG = {
  'ACTIVE': { text: '正常', tagType: 'success', icon: 'mdi:check-circle', iconClass: 'text-green-600', bgClass: 'bg-green-100' },
  'RISK': { text: '风险', tagType: 'warning', icon: 'mdi:alert', iconClass: 'text-orange-600', bgClass: 'bg-orange-100' },
  'CAPTCHA': { text: '验证码', tagType: 'warning', icon: 'mdi:shield-alert', iconClass: 'text-yellow-600', bgClass: 'bg-yellow-100' },
  'INVALID_PWD': { text: '密码异常', tagType: 'danger', icon: 'mdi:lock-alert', iconClass: 'text-red-600', bgClass: 'bg-red-100' },
  'EXPIRED': { text: '已过期', tagType: 'info', icon: 'mdi:clock-alert', iconClass: 'text-gray-600', bgClass: 'bg-gray-100' },
  'BANNED': { text: '已封禁', tagType: 'danger', icon: 'mdi:block-helper', iconClass: 'text-red-600', bgClass: 'bg-red-100' }
}
const DEFAULT_ACCOUNT_STATUS = { text: '未知', tagType: 'info', icon: 'mdi:help-circle', iconClass: 'text-gray-600', bgClass: 'bg-gray-100' }
const getAccountStatusConfig = (status, configKey) => {
  const config = ACCOUNT_STATUS_CONFIG[status] || DEFAULT_ACCOUNT_STATUS
  return configKey ? config[configKey] : config
}
const getAccountStatusText = (status) => getAccountStatusConfig(status, 'text') || status
const getAccountStatusTagType = (status) => getAccountStatusConfig(status, 'tagType')
const getAccountStatusIcon = (status) => getAccountStatusConfig(status, 'icon')
const getAccountStatusIconClass = (status) => getAccountStatusConfig(status, 'iconClass')
const getAccountStatusBgClass = (status) => getAccountStatusConfig(status, 'bgClass')

const platformNameMap = ref({})
function getPlatformName(platformId) {
  if (!platformId) return '-'
  return platformNameMap.value[platformId] || platformId
}

const fetchNodeList = async () => {
  loading.value = true
  try {
    const response = await actionApi.getNodes()
    if (response.code === 0) {
      nodeList.value = response.data || []
    } else {
      ElMessage.error(`获取行动节点列表失败: ${response.message}`)
      nodeList.value = []
    }
  } catch (error) {
    ElMessage.error('获取行动节点列表失败')
    nodeList.value = []
  } finally {
    loading.value = false
  }
}

const fetchComponentList = async () => {
  loading.value = true
  try {
    const result = await getPaginatedData(
      actionApi.getBaseComponents,
      {
        page: pagination.value.page,
        page_size: pagination.value.pageSize
      }
    )
    
    componentList.value = result.items
    pagination.value = {
      ...pagination.value,
      ...result.pagination
    }
  } catch (error) {
    ElMessage.error('获取基础组件列表失败')
  } finally {
    loading.value = false
  }
}

const handlePageChange = (page) => {
  pagination.value.page = page
  fetchComponentList()
}

const handlePageSizeChange = (pageSize) => {
  pagination.value.pageSize = pageSize
  pagination.value.page = 1
  fetchComponentList()
}

const fetchHandleList = async () => {
  loading.value = true
  try {
    const result = await getPaginatedData(
      actionApi.getNodeHandles,
      {
        page: handlePagination.value.page,
        page_size: handlePagination.value.pageSize
      }
    )
    
    handleList.value = result.items
    handlePagination.value = {
      ...handlePagination.value,
      ...result.pagination
    }
  } catch (error) {
    ElMessage.error('获取节点接口列表失败')
    handleList.value = []
  } finally {
    loading.value = false
  }
}

const handleHandlePageChange = (page) => {
  handlePagination.value.page = page
  fetchHandleList()
}

const handleHandlePageSizeChange = (pageSize) => {
  handlePagination.value.pageSize = pageSize
  handlePagination.value.page = 1
  fetchHandleList()
}

const fetchAllNodeHandles = async () => {
  allNodeHandlesLoading.value = true
  try {
    const response = await actionApi.getAllNodeHandles()
    if (response.code === 0) {
      allNodeHandles.value = response.data || []
    } else {
      ElMessage.error(`获取节点接口选项失败: ${response.message}`)
      allNodeHandles.value = []
    }
  } catch (error) {
    ElMessage.error('获取节点接口选项失败')
    allNodeHandles.value = []
  } finally {
    allNodeHandlesLoading.value = false
  }
}

const resetHandleForm = () => {
  handleFormData.value = {
    handle_name: '',
    type: '',
    label: '',
    color: '#409EFF',
    custom_style: {},
    other_compatible_interfaces: []
  }
  if (handleFormRef.value) {
    handleFormRef.value.clearValidate()
  }
}

const handleHandleDialogOpen = async () => {
  resetHandleForm()
  await fetchAllNodeHandles()
}

const handleHandleDialogClose = () => {
  resetHandleForm()
}

const handleSubmitHandle = async () => {
  if (!hasPerm(PERM.operations.action.config.create)) {
    ElMessage.warning('暂无操作权限')
    return
  }
  if (!handleFormRef.value) return
  
  try {
    await handleFormRef.value.validate()
    
    handleSubmitting.value = true
    
    const submitData = {
      handle_name: handleFormData.value.handle_name,
      type: handleFormData.value.type,
      label: handleFormData.value.label
    }
    
    if (handleFormData.value.color) {
      submitData.color = handleFormData.value.color
    }
    
    if (handleFormData.value.custom_style && Object.keys(handleFormData.value.custom_style).length > 0) {
      submitData.custom_style = handleFormData.value.custom_style
    }
    
    if (Array.isArray(handleFormData.value.other_compatible_interfaces)) {
      submitData.other_compatible_interfaces = handleFormData.value.other_compatible_interfaces
    } else {
      submitData.other_compatible_interfaces = []
    }
    
    const response = await actionApi.createNodeHandle(submitData)
    
    if (response.code === 0) {
      ElMessage.success('新增节点接口成功')
      handleDialogVisible.value = false
      await fetchHandleList()
      await fetchStatistics()
    } else {
      ElMessage.error(`新增节点接口失败: ${response.message}`)
    }
  } catch (error) {
    ElMessage.error(`新增节点接口失败: ${error.message}`)
  } finally {
    handleSubmitting.value = false
  }
}

const componentDetail = ref(null)
const handleDraft = ref(null)
const handleBusy = ref(false)
onDeactivated(() => {
  componentDetail.value = null
  handleDraft.value = null
  accountDialogVisible.value = false
  accountDetailDialogVisible.value = false
  mobileResources.value?.closeAccount?.()
})

/** """复制展示属性，避免修改或取消时污染列表。""" */
const handleViewHandle = (handle) => {
  if (!hasPerm(PERM.operations.action.config.read)) return
  handleDraft.value = { ...handle, custom_style: { ...handle.custom_style } }
}

/** """确认删除或提交展示属性，成功后刷新当前端的列表。""" */
async function submitHandle(remove) {
  const item = handleDraft.value
  const permission = PERM.operations.action.config
  if (!item || handleBusy.value || !hasPerm(remove ? permission.delete : permission.update)) return
  if (!remove && (!item.label?.trim() || !item.color)) return ElMessage.warning('请填写标签并选择颜色')
  handleBusy.value = true
  try {
    if (remove) {
      await ElMessageBox.confirm(`确定删除接口“${item.handle_name}”？被引用的接口不能删除。`, '删除节点接口', {
        customClass: 'touch-confirm', type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消'
      })
      if (item !== handleDraft.value) return
      await actionApi.deleteNodeHandle(item.id)
      if (handleList.value.length === 1 && handlePagination.value.page > 1) handlePagination.value.page--
    } else {
      const { label, color, custom_style } = item
      await actionApi.updateNodeHandle(item.id, { label: label.trim(), color, custom_style })
    }
    handleDraft.value = null
    ElMessage.success(remove ? '接口已删除' : '接口已更新')
    if (isMobile.value) await mobileResources.value?.load()
    else if (activeTab.value === 'nodeHandles') await fetchHandleList()
    if (remove) await fetchStatistics()
  } catch {
    // 操作失败时保留草稿，错误由请求层展示。
  } finally {
    handleBusy.value = false
  }
}

const fetchStatistics = async () => {
  statisticsReady.value = false
  try {
    const response = await actionApi.getStatistics()
    if (response.code === 0 && response.data && typeof response.data === 'object') {
      statistics.value = response.data
      statisticsReady.value = true
    } else {
      ElMessage.error(`获取统计数据失败: ${response.message}`)
    }
  } catch (error) {
    ElMessage.error('获取统计数据失败')
  }
}

async function fetchPlatformOptions() {
  platformOptionsLoading.value = true
  try {
    const res = await platformApi.getPlatformFilterPlatforms()
    if (res && res.code === 0 && Array.isArray(res.data)) {
      platformOptions.value = res.data
      const map = {}
      res.data.forEach(p => { map[p.id] = p.name })
      platformNameMap.value = map
    } else {
      platformOptions.value = []
    }
  } catch (e) {
    platformOptions.value = []
  } finally {
    platformOptionsLoading.value = false
  }
}

async function fetchAccountList() {
  loading.value = true
  try {
    const result = await getPaginatedData(actionApi.getAccountList, {
      page: accountPagination.value.page,
      page_size: accountPagination.value.pageSize,
      platform_id: accountFilterPlatformId.value || undefined
    })
    accountList.value = result.items || []
    accountPagination.value = {
      ...accountPagination.value,
      total: result.pagination.total ?? 0,
      page: result.pagination.page ?? 1,
      pageSize: result.pagination.pageSize ?? accountPagination.value.pageSize,
      totalPages: result.pagination.totalPages ?? 0
    }
  } catch (e) {
    accountList.value = []
  } finally {
    loading.value = false
  }
}

async function handleAccountDialogOpen() {
  accountFormLoading.value = true
  try {
    const result = await actionApi.getAccountProviders()
    if (!accountDialogVisible.value) return
    accountProviders.value = result.data || []
  } catch {
    accountDialogVisible.value = false
    return
  } finally {
    accountFormLoading.value = false
  }
  if (platformOptions.value.length === 0) {
    fetchPlatformOptions()
  }
  if (accountDialogMode.value === 'edit' && currentAccountId.value) {
    accountFormLoading.value = true
    loadAccountForEdit()
  } else {
    resetAccountForm()
  }
}

function handleAccountDialogClosed() {
  accountDialogMode.value = 'create'
  currentAccountId.value = null
  accountFormLoading.value = false
  resetAccountForm()
}

function resetAccountForm() {
  accountFormData.value = accountDraft()
  accountFormRef.value?.clearValidate()
}

async function loadAccountForEdit() {
  if (!currentAccountId.value) return
  const id = currentAccountId.value
  try {
    const res = await actionApi.getAccountDetail(currentAccountId.value)
    if (!accountDialogVisible.value || id !== currentAccountId.value) return
    if (res.code !== 0 || !res.data) {
      accountFormLoading.value = false
      accountDialogVisible.value = false
      return
    }
    accountFormData.value = accountDraft(res.data)
    accountFormRef.value?.clearValidate()
  } catch (e) {
    accountDialogVisible.value = false
  } finally {
    accountFormLoading.value = false
  }
}

async function handleSubmitAccount() {
  const required = accountDialogMode.value === 'edit'
    ? PERM.operations.action.account.update
    : PERM.operations.action.account.create
  if (!hasPerm(required)) {
    ElMessage.warning('暂无操作权限')
    return
  }
  if (!accountFormRef.value) return
  try {
    await accountFormRef.value.validate()
    accountSubmitting.value = true
    const config = accountFormData.value.rate_limit
    if (config.strategy !== 'none' && !(config.max_requests > 0)) {
      ElMessage.warning('请填写大于零的最大请求数')
      return
    }
    const payload = accountPayload(accountFormData.value, interactiveAccount.value)
    if (accountDialogMode.value === 'edit') {
      const res = await actionApi.updateAccount(currentAccountId.value, payload)
      if (res.code === 0) {
        ElMessage.success('更新采集账号成功')
        accountDialogVisible.value = false
        await fetchAccountList()
        await fetchStatistics()
      } else {
        ElMessage.error(res.message || '更新失败')
      }
    } else {
      const res = await actionApi.createAccount(payload)
      if (res.code === 0) {
        ElMessage.success('新增采集账号成功')
        accountDialogVisible.value = false
        await fetchAccountList()
        await fetchStatistics()
      } else {
        ElMessage.error(res.message || '创建失败')
      }
    }
  } catch (e) {
  } finally {
    accountSubmitting.value = false
  }
}

async function handleViewAccount(account) {
  if (!hasPerm(PERM.operations.action.account.detailRead)) return
  const request = ++detailRequest
  accountEditing.value = false
  accountDetailDialogVisible.value = true
  accountDetailData.value = null
  accountDetailLoading.value = true
  try {
    const res = await actionApi.getAccountDetail(account.id)
    if (request !== detailRequest || !accountDetailDialogVisible.value || !hasPerm(PERM.operations.action.account.detailRead)) return
    if (res.code === 0 && res.data) {
      accountDetailData.value = res.data
    } else {
      ElMessage.error(res.message || '获取详情失败')
      accountDetailDialogVisible.value = false
    }
  } catch (e) {
    if (request !== detailRequest) return
    ElMessage.error(e?.message || '获取详情失败')
    accountDetailDialogVisible.value = false
  } finally {
    if (request === detailRequest) accountDetailLoading.value = false
  }
}

/** """操作成功后保持详情打开，同步更新列表中的登录和占用状态。""" */
function refreshAccountDetail() {
  if (accountDetailData.value) handleViewAccount(accountDetailData.value)
  fetchAccountList()
}

function handleEditAccount(account) {
  accountDialogMode.value = 'edit'
  currentAccountId.value = account.id
  accountDialogVisible.value = true
}

async function handleDeleteAccount(account) {
  let impact = ''
  if (hasPerm(PERM.operations.action.account.detailRead)) {
    try {
      impact = impactSummary((await actionApi.getAccountImpact(account.id)).data)
    } catch { return }
  }
  ElMessageBox.confirm(`确定要删除采集账号「${account.account_name}」吗？${impact}`, '确认删除', {
    confirmButtonText: '确定删除',
    cancelButtonText: '取消',
    type: 'warning'
  })
    .then(async () => {
      try {
        await actionApi.deleteAccount(account.id)
        ElMessage.success('已删除采集账号')
        await fetchAccountList()
        await fetchStatistics()
      } catch (e) {
        ElMessage.error(e?.message || '删除失败')
      }
    })
    .catch(() => {})
}

function handleAccountPageChange(page) {
  accountPagination.value.page = page
  fetchAccountList()
}

function handleAccountPageSizeChange(pageSize) {
  accountPagination.value.pageSize = pageSize
  accountPagination.value.page = 1
  fetchAccountList()
}

watch([activeTab, isMobile, mobileResourceRevision], ([newTab, mobile]) => {
  if (mobile) return
  if (!hasPerm(actionTabPermissions[newTab]?.access)) return
  if (newTab === 'nodes') {
    fetchNodeList()
  } else if (newTab === 'nodeHandles') {
    fetchHandleList()
  } else if (newTab === 'baseComponents') {
    fetchComponentList()
  } else if (newTab === 'accounts') {
    fetchPlatformOptions().then(() => fetchAccountList())
  }
})

watch(resourceTabs, (tabs) => {
  const flattened = tabs.flatMap(item => [item, ...(item.children || [])])
  const current = flattened.find(item => item.key === activeTab.value)
  if (current && !current.disabled) return
  activeTab.value = flattened.find(item => !item.disabled)?.key || ''
}, { immediate: true })

watch(() => [route?.path, route?.query?.tab, route?.query?.account_id], async ([path, tab, id]) => {
  if (path !== '/action/resource-config' || tab !== 'accounts') return
  if (!hasPerm(actionTabPermissions.accounts.access) || !hasPerm(actionTabReadPermissions.accounts)) return
  activeTab.value = 'accounts'
  if (typeof id !== 'string' || !/^[\w.-]{1,128}$/.test(id) || !hasPerm(PERM.operations.action.account.detailRead)) return
  await nextTick()
  if (route.query.account_id !== id) return
  if (isMobile.value) mobileResources.value?.openDetail({ id })
  else handleViewAccount({ id })
}, { immediate: true })

watch(() => hasPerm(PERM.operations.action.account.detailRead), allowed => {
  if (allowed) return
  accountDetailDialogVisible.value = false
  accountDetailData.value = null
  if (currentAccountId.value) accountDialogVisible.value = false
})

onMounted(() => {
  if (hasPerm(PERM.operations.action.config.read)) fetchStatistics()
  if (isMobile.value) return
  if (activeTab.value === 'nodes' && hasPerm(actionTabPermissions.nodes.access)) fetchNodeList()
  if (activeTab.value === 'baseComponents') {
    fetchComponentList()
  } else if (activeTab.value === 'nodeHandles') {
    fetchHandleList()
  } else if (activeTab.value === 'accounts') {
    fetchPlatformOptions().then(() => fetchAccountList())
  }
})
</script>

<style>
.el-dialog.phone-handle-editor {
  display:flex;
  flex-direction:column;
  height:var(--mobile-viewport-height,100dvh);
  margin-top:var(--mobile-viewport-top,0);
  padding-bottom:max(14px,env(safe-area-inset-bottom));
}
.phone-handle-editor .el-dialog__body { flex:1; overflow:auto; overscroll-behavior:contain }
.phone-handle-editor .el-dialog__footer { border-top:1px solid #dce5ef }
.phone-handle-editor .el-button,.phone-handle-editor .el-input__wrapper { min-height:44px }
.phone-handle-editor .el-input__inner { font-size:16px }
.phone-handle-editor .el-dialog__footer .el-button { margin:0; flex:1 }
.phone-handle-editor .key-value-editor .el-button { min-width:44px }
</style>
