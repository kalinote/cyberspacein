<template>
    <div :class="isMobile ? 'bg-gray-50' : 'h-screen flex flex-col bg-white'">
        <Header />
        <main v-if="isMobile" class="mobile-action-page">
            <el-alert v-if="mobileLoadError" :title="mobileLoadError" type="error" :closable="false" show-icon class="mb-4" />
            <div v-if="mobileInitialLoading || (loadingActionData && !actionData.id)" class="mobile-action-loading" role="status"><el-skeleton :rows="8" animated /><p>正在加载行动状态与节点信息…</p></div>
            <div v-else-if="!actionData.id" class="mobile-action-loading"><p>暂时无法读取行动信息</p><el-button type="primary" :loading="loadingActionData" @click="loadActionData">重新加载</el-button></div>
            <div v-else v-loading="loadingActionData" class="mobile-action-list">
                <MobileActionCard :action="actionData" :show-detail="false" :interactive="false" />
                <div class="mobile-action-heading"><h2>节点执行情况</h2><el-button :loading="loadingActionData" @click="loadActionData">刷新</el-button></div>
                <div class="mobile-node-filters" aria-label="节点筛选">
                    <button v-for="item in [{ value: 'all', label: '全部节点' }, { value: 'attention', label: '需关注' }, { value: 'running', label: '执行中' }]" :key="item.value" type="button" :class="{ active: mobileNodeFilter === item.value }" :aria-pressed="mobileNodeFilter === item.value" @click="mobileNodeFilter = item.value">{{ item.label }}</button>
                </div>
                <button v-for="node in mobileNodeRows" :key="node.id" type="button" class="mobile-node-card"
                    @click="handleNodeClick({ node: { id: node.id } }); mobileNodeVisible = true">
                    <div><strong>{{ getNodeName(node.id) }}</strong><el-tag :type="getStatusTagType(node.detail.status)" size="small">{{ getStatusText(node.detail.status) }}</el-tag></div>
                    <p v-if="node.detail.errorMessage" class="mobile-node-error">{{ node.detail.errorMessage }}</p>
                    <p v-else-if="node.detail.status === ACTION_STATUS.AWAITING_APPROVAL" class="text-amber-700">需要人工审批，点击查看会话</p>
                    <p v-else-if="node.detail.skip_reason">{{ node.detail.skip_reason }}</p>
                    <p v-else>{{ node.detail.finished ? '查看执行结果与日志' : `执行进度 ${Math.round(node.detail.progress || 0)}%` }}</p>
                </button>
                <el-empty v-if="!loadingActionData && !mobileNodeRows.length" description="暂无此状态的节点" :image-size="64" />
                <el-button v-if="elements.length" @click="mobileGraphVisible = true">查看执行流程图</el-button>
                <details class="mobile-action-info"><summary>行动信息</summary><p>{{ actionData.description || '暂无描述' }}</p><p>开始：{{ formatDateTime(actionData.startTime) }}</p><p>结束：{{ formatDateTime(actionData.endTime) }}</p><p>耗时：{{ formatDuration(actionData.duration) }}</p><p>执行期限：{{ actionData.implementationPeriod > 0 ? formatDuration(actionData.implementationPeriod) : '未限制' }}</p></details>
            </div>
            <MobileSheet v-model="mobileNodeVisible" :title="selectedNodeId ? getNodeName(selectedNodeId) : '节点详情'" @closed="selectedNodeId = null">
                <div v-if="selectedNodeDetail" class="mobile-action-panel mobile-node-panel">
                    <el-tag :type="getStatusTagType(selectedNodeDetail.status)">{{ getStatusText(selectedNodeDetail.status) }}</el-tag>
                    <el-alert v-if="selectedNodeDetail.errorMessage" :title="selectedNodeDetail.errorMessage" type="error" :closable="false" show-icon />
                    <el-alert v-else-if="selectedNodeDetail.skip_reason" :title="selectedNodeDetail.skip_reason" type="info" :closable="false" />
                    <el-alert v-else-if="selectedNodeDetail.finished" :title="getStatusText(selectedNodeDetail.status)" :type="selectedNodeDetail.status === ACTION_STATUS.COMPLETED ? 'success' : 'warning'" :closable="false" />
                    <el-button v-if="selectedNodeDetail.status === ACTION_STATUS.AWAITING_APPROVAL && canReadAnalysisSession" :disabled="!selectedNodeDetail.extension_state?.session_id" type="warning" @click="openAnalysisSession">打开审批会话</el-button>
                    <el-button v-if="selectedNodeDetail.embedded_action_id || selectedNodeDetail.node_kind === 'encapsulated'" :disabled="!selectedNodeDetail.embedded_action_id" @click="embeddedDetailVisible = true">查看内部行动与日志</el-button>
                    <details v-if="selectedNodeDetail.outputs" open><summary>输出结果</summary><pre><code v-html="highlightJSON(selectedNodeDetail.outputs)"></code></pre></details>
                    <details v-if="selectedNodeDetail.inputs"><summary>输入数据</summary><pre><code v-html="highlightJSON(selectedNodeDetail.inputs)"></code></pre></details>
                    <details v-if="selectedNodeConfigs"><summary>配置参数</summary><pre><code v-html="highlightJSON(selectedNodeConfigs)"></code></pre></details>
                    <details><summary>执行信息</summary><p>开始：{{ formatDateTime(selectedNodeDetail.startTime, { includeSecond: true }) }}</p><p>结束：{{ formatDateTime(selectedNodeDetail.endTime, { includeSecond: true }) }}</p><p v-if="selectedNodeDetail.handler">执行器：{{ selectedNodeDetail.handler }}</p></details>
                    <div class="mobile-action-heading"><h3>执行日志</h3><el-button :loading="isLoadingNodeLogs" @click="fetchNodeLogs(selectedNodeId, true)">刷新</el-button></div>
                    <div class="mobile-node-log-filters">
                        <el-select v-model="logFilters.level" aria-label="日志级别" clearable placeholder="全部级别"><el-option v-for="level in ['TRACE', 'DEBUG', 'INFO', 'WARNING', 'ERROR', 'FATAL']" :key="level" :value="level" :label="level" /></el-select>
                        <el-input v-model="logFilters.keyword" aria-label="搜索日志" clearable placeholder="搜索日志" />
                    </div>
                    <details><summary>更多日志筛选</summary><el-select v-model="logFilters.source" aria-label="日志来源" clearable placeholder="全部来源"><el-option v-for="source in ['sdk', 'logging', 'stdout', 'stderr', 'exception', 'system', 'native', 'subflow', 'orchestrator']" :key="source" :value="source" :label="source" /></el-select><el-select v-model="logFilters.componentRunId" aria-label="执行组件" clearable placeholder="全部组件"><el-option v-for="run in selectedNodeDetail.component_runs || []" :key="run.component_run_id" :value="run.component_run_id" :label="getComponentName(run.component_id)" /></el-select></details>
                    <el-button v-if="nodeLogState[selectedNodeId]?.previousCursor && selectedNodeLogs.length < 5000" :loading="isLoadingNodeLogs" @click="fetchNodeLogs(selectedNodeId, false, true)">加载更早日志</el-button>
                    <div v-loading="isLoadingNodeLogs" class="mobile-node-logs">
                        <article v-for="(log, index) in selectedNodeLogs" :key="log.event_id || index" :class="getLogLevelClass(log.level)">
                            <div><time>{{ formatLogTime(log.occurred_at) }}</time><strong :class="getLogLevelTextClass(log.level)">{{ log.level }}</strong><el-button text aria-label="复制日志内容" @click="copyLogContent(log)"><Icon icon="mdi:content-copy" /></el-button></div>
                            <p>{{ log.message }}<template v-if="log.exception">{{ '\n' + log.exception }}</template></p>
                            <el-tag v-if="log.truncated || log.fields?.truncated" type="warning" size="small">已截断</el-tag>
                            <details v-if="hasLogMetadata(log)"><summary>元数据</summary><pre>{{ formatLogMetadata(log) }}</pre></details>
                        </article>
                        <p v-if="!isLoadingNodeLogs && !selectedNodeLogs.length" class="text-center text-sm text-gray-500 py-6">暂无日志</p>
                    </div>
                </div>
                <el-empty v-else description="节点暂无执行信息" :image-size="64" />
            </MobileSheet>
            <MobileSheet v-model="mobileGraphVisible" title="执行流程图" destroy-on-close>
                <div class="mobile-action-graph"><VueFlow v-if="mobileGraphVisible" v-model="elements" :node-types="nodeTypes" :min-zoom="0.15" :max-zoom="4" :nodes-draggable="false" :nodes-connectable="false" fit-view-on-init
                    @node-click="handleNodeClick($event); mobileGraphVisible = false; mobileNodeVisible = true"><Background /><Controls /></VueFlow></div>
            </MobileSheet>
            <MobileActionBar v-if="!mobileInitialLoading && actionData.id && mobileOperations.length && hasPerm(PERM.operations.action.instance.execute)" aria-label="行动控制">
                <el-button v-for="operation in mobileOperations" :key="operation" :type="operation === 'stop' ? 'danger' : 'primary'"
                    :loading="Boolean(mobileBusyId)" @click="operateAction(actionData, operation)">{{ getActionOperationLabel(actionData.status, operation) }}</el-button>
            </MobileActionBar>
        </main>
        <template v-else>

        <SimplePageHeader :title="actionData.name || '行动详情'" />
        <el-alert v-if="actionData.start_blocked_reason" title="启动被拦截" :description="actionData.start_blocked_reason" type="warning" :closable="false" show-icon />

        <div class="flex-1 flex overflow-hidden">
            <!-- 流程图区域 -->
            <div class="flex-1 h-full relative bg-gray-50">
                <div v-if="loadingNodeConfigs || loadingActionData" class="absolute inset-0 flex items-center justify-center bg-gray-50 z-10">
                    <div class="flex flex-col items-center text-center">
                        <Icon icon="mdi:loading" class="block text-4xl text-blue-500 animate-spin mb-2" />
                        <p class="text-gray-600">{{ loadingNodeConfigs ? '加载节点配置中...' : '加载行动数据中...' }}</p>
                    </div>
                </div>
                <VueFlow 
                    v-model="elements" 
                    :node-types="nodeTypes"
                    :default-zoom="1.5" 
                    :min-zoom="0.2" 
                    :max-zoom="4"
                    :nodes-draggable="false"
                    :nodes-connectable="false"
                    :elements-selectable="true"
                    @node-click="handleNodeClick"
                    @pane-click="handlePaneClick"
                    class="h-full w-full"
                >
                    <Background pattern-color="#aaa" :gap="18" />
                    <Controls />
                </VueFlow>
                <div v-if="elements.length === 0 && !loadingNodeConfigs && !loadingActionData" class="absolute inset-0 flex items-center justify-center bg-gray-50 z-10">
                    <div class="text-center text-gray-400">
                        <Icon icon="mdi:graph-outline" class="text-6xl mb-4" />
                        <p>暂无节点数据</p>
                    </div>
                </div>
            </div>

            <!-- 右侧边栏 -->
            <div 
                class="bg-white flex flex-col border-l border-gray-200 relative shrink-0 group overflow-hidden"
                :class="{ 'transition-[width] duration-300': !isRightResizing }"
                :style="{ width: collapsedState.actionInfo ? '48px' : rightSidebarWidth + 'px' }"
            >
                <div
                    v-show="!collapsedState.actionInfo"
                    class="px-4 pt-4 pb-2 border-b border-gray-200 shrink-0 flex items-center justify-center relative"
                >
                    <h3 class="text-base font-semibold text-gray-800 text-center">行动信息</h3>
                    <el-tooltip content="折叠行动信息" placement="left">
                        <el-button
                            type="primary"
                            link
                            circle
                            class="absolute right-3"
                            aria-label="折叠行动信息"
                            @click="toggleCollapse('actionInfo')"
                        >
                            <Icon icon="mdi:chevron-right" />
                        </el-button>
                    </el-tooltip>
                </div>
                <div v-show="!collapsedState.actionInfo" class="p-4 flex flex-col gap-4 flex-1 overflow-y-auto min-h-0">
                    <!-- 基本信息卡片 -->
                    <div class="bg-gray-50 rounded-xl p-4 border border-gray-200">
                        <h4 class="text-sm font-semibold text-gray-800 mb-3 flex items-center justify-between">
                            <span>基本信息</span>
                            <el-tag
                                v-if="actionData.debug"
                                size="small"
                                effect="plain"
                                class="border-slate-300! text-slate-600! bg-slate-50!"
                            >
                                调试
                            </el-tag>
                        </h4>
                        <div class="space-y-3">
                            <div>
                                <label class="text-xs text-gray-500">标题</label>
                                <p class="text-sm font-medium text-gray-900 mt-1">{{ actionData.name }}</p>
                            </div>
                            <div>
                                <label class="text-xs text-gray-500">描述</label>
                                <p class="text-sm text-gray-700 mt-1">{{ actionData.description || '无' }}</p>
                            </div>
                            <div>
                                <label class="text-xs text-gray-500">执行期限</label>
                                <p class="text-sm text-gray-700 mt-1">
                                    {{ actionData.implementationPeriod > 0 ? formatDuration(actionData.implementationPeriod) : '未限制' }}
                                </p>
                            </div>
                            <div>
                                <label class="text-xs text-gray-500">执行模式</label>
                                <p class="text-sm text-gray-700 mt-1">
                                    {{ actionData.schedulingMode === 'streaming' ? '异步执行' : '同步执行' }}
                                </p>
                            </div>
                        </div>
                    </div>

                    <!-- 执行状态卡片 -->
                    <div class="bg-gray-50 rounded-xl p-4 border border-gray-200">
                        <h4 class="text-sm font-semibold text-gray-800 mb-3">执行状态</h4>
                        <div class="space-y-3">
                            <div>
                                <label class="text-xs text-gray-500">总体状态</label>
                                <div class="mt-1">
                                    <el-tag :type="getStatusTagType(actionData.status)" size="small" class="border-0">
                                        {{ getStatusText(actionData.status) }}
                                    </el-tag>
                                </div>
                            </div>
                            <div>
                                <label class="text-xs text-gray-500">总体进度</label>
                                <div class="mt-1">
                                    <div class="flex items-center justify-between text-xs text-gray-600 mb-1">
                                        <span>{{ actionData.progress }}%</span>
                                    </div>
                                    <div class="h-2 bg-gray-200 rounded-full overflow-hidden">
                                        <div 
                                            class="h-full bg-linear-to-r from-blue-500 to-cyan-400 rounded-full transition-all duration-300"
                                            :style="{ width: actionData.progress + '%' }"
                                        ></div>
                                    </div>
                                </div>
                            </div>
                            <div v-if="actionData.startTime">
                                <label class="text-xs text-gray-500">开始时间</label>
                                <p class="text-sm text-gray-700 mt-1">{{ formatDateTime(actionData.startTime, { includeSecond: true }) }}</p>
                            </div>
                            <div v-if="actionData.endTime">
                                <label class="text-xs text-gray-500">结束时间</label>
                                <p class="text-sm text-gray-700 mt-1">{{ formatDateTime(actionData.endTime, { includeSecond: true }) }}</p>
                            </div>
                            <div v-if="actionData.duration">
                                <label class="text-xs text-gray-500">执行时间</label>
                                <p class="text-sm text-gray-700 mt-1">{{ formatDuration(actionData.duration) }}</p>
                            </div>
                            <div v-if="executingNodes.length > 0">
                                <label class="text-xs text-gray-500">当前执行节点</label>
                                <p class="text-sm mt-1">
                                    <span
                                        v-for="(nodeId, index) in executingNodes"
                                        :key="nodeId"
                                    >
                                        <span
                                            class="text-blue-600 cursor-pointer hover:text-blue-800"
                                            @click="scrollToNode(nodeId)"
                                        >
                                            {{ getNodeName(nodeId) }}
                                        </span>
                                        <span v-if="index < executingNodes.length - 1">, </span>
                                    </span>
                                </p>
                            </div>
                        </div>
                    </div>
                </div>

                <!-- 调整大小手柄 -->
                <div 
                    v-show="!collapsedState.actionInfo"
                    class="absolute top-0 bottom-0 -left-1 w-2 cursor-col-resize z-10 flex justify-center hover:bg-blue-100/50 transition-colors"
                    @mousedown.prevent="startRightResize"
                >
                    <div class="w-px h-full bg-gray-200 group-hover:bg-blue-400 transition-colors" :class="{ 'bg-blue-600!': isRightResizing }"></div>
                </div>
                <button
                    v-if="collapsedState.actionInfo"
                    type="button"
                    class="flex-1 flex flex-col items-center gap-2 py-4 text-gray-600 hover:bg-gray-50 hover:text-blue-600 transition-colors"
                    aria-label="展开行动信息"
                    @click="toggleCollapse('actionInfo')"
                >
                    <Icon icon="mdi:chevron-left" class="text-lg" />
                    <span class="text-sm font-medium tracking-widest" style="writing-mode: vertical-rl;">行动信息</span>
                </button>
            </div>
        </div>

        <!-- 底部节点详细信息栏 -->
        <div 
            class="bg-white border-t border-gray-200 overflow-hidden shrink-0 relative"
            :class="{ 'transition-[height] duration-300': !isNodeDetailResizing }"
            :style="{ height: nodeDetailExpanded ? nodeDetailHeight + 'px' : '0px' }"
        >
            <div
                v-if="nodeDetailExpanded"
                class="absolute left-0 right-0 -top-1 h-2 cursor-row-resize z-20 flex items-center justify-center group hover:bg-blue-100/50 transition-colors"
                title="拖动调整节点详细信息高度"
                role="separator"
                aria-label="调整节点详细信息高度"
                aria-orientation="horizontal"
                @mousedown.prevent="startNodeDetailResize"
            >
                <div
                    class="h-1 w-12 rounded-full bg-gray-300 group-hover:bg-blue-400 transition-colors"
                    :class="{ 'bg-blue-600!': isNodeDetailResizing }"
                ></div>
            </div>
            <div v-if="nodeDetailExpanded" class="h-full flex flex-col">
                <div class="px-6 py-3 border-b border-gray-200 flex items-center justify-between shrink-0">
                    <div class="flex items-center gap-3">
                        <h3 class="text-base font-semibold text-gray-800">节点详细信息</h3>
                        <el-tag v-if="selectedNodeDetail" :type="getStatusTagType(selectedNodeDetail.status)" size="small" class="border-0">
                            {{ getStatusText(selectedNodeDetail.status) }}
                        </el-tag>
                    </div>
                    <el-button type="primary" link size="small" @click="toggleCollapse('nodeDetail')">
                        <template #icon>
                            <Icon :icon="collapsedState.nodeDetail ? 'mdi:chevron-up' : 'mdi:chevron-down'" />
                        </template>
                        {{ collapsedState.nodeDetail ? '展开' : '折叠' }}
                    </el-button>
                </div>
                <div v-if="selectedNodeDetail" class="flex-1 overflow-y-auto p-6">
                    <div class="space-y-6">
                        <!-- 基本信息 -->
                        <div>
                            <h4 class="text-sm font-semibold text-gray-800 mb-3">基本信息</h4>
                            <div class="grid grid-cols-2 gap-4">
                                <div>
                                    <label class="text-xs text-gray-500">节点名称</label>
                                    <p class="text-sm font-medium text-gray-900 mt-1">{{ getNodeName(selectedNodeId) }}</p>
                                </div>
                                <div>
                                    <label class="text-xs text-gray-500">执行状态</label>
                                    <div class="mt-1">
                                        <el-tag :type="getStatusTagType(selectedNodeDetail.status)" size="small" class="border-0">
                                            {{ getStatusText(selectedNodeDetail.status) }}
                                        </el-tag>
                                    </div>
                                </div>
                                <div v-if="selectedNodeDetail.node_kind">
                                    <label class="text-xs text-gray-500">节点一级类型</label>
                                    <p class="text-sm text-gray-700 mt-1">{{ selectedNodeDetail.node_kind }}</p>
                                </div>
                                <div v-if="selectedNodeDetail.driver">
                                    <label class="text-xs text-gray-500">执行驱动</label>
                                    <p class="text-sm text-gray-700 mt-1">{{ selectedNodeDetail.driver }}</p>
                                </div>
                                <div v-if="selectedNodeDetail.handler">
                                    <label class="text-xs text-gray-500">执行 Handler</label>
                                    <p class="text-sm text-gray-700 mt-1">{{ selectedNodeDetail.handler }}</p>
                                </div>
                                <div v-if="selectedNodeDetail.startTime">
                                    <label class="text-xs text-gray-500">开始时间</label>
                                    <p class="text-sm text-gray-700 mt-1">{{ formatDateTime(selectedNodeDetail.startTime, { includeSecond: true }) }}</p>
                                </div>
                                <div v-if="selectedNodeDetail.endTime">
                                    <label class="text-xs text-gray-500">结束时间</label>
                                    <p class="text-sm text-gray-700 mt-1">{{ formatDateTime(selectedNodeDetail.endTime, { includeSecond: true }) }}</p>
                                </div>
                            </div>
                        </div>

                        <el-alert
                            v-if="selectedNodeDetail.skip_reason"
                            :title="selectedNodeDetail.skip_reason"
                            type="info"
                            show-icon
                            :closable="false"
                        />

                        <div
                            v-if="selectedNodeDetail.embedded_action_id || selectedNodeDetail.node_kind === 'encapsulated'"
                            class="rounded-lg border border-teal-200 bg-teal-50 p-4"
                        >
                            <div class="flex items-center justify-between gap-4">
                                <div>
                                    <p class="text-sm font-semibold text-teal-900">嵌入式子行动</p>
                                    <p class="mt-1 text-xs text-teal-700">
                                        状态 {{ selectedNodeDetail.child_status || '尚未启动' }}，
                                        进度 {{ selectedNodeDetail.child_progress || 0 }}%
                                    </p>
                                </div>
                                <el-button
                                    type="primary"
                                    :disabled="!selectedNodeDetail.embedded_action_id"
                                    @click="embeddedDetailVisible = true"
                                >
                                    查看内部蓝图与日志
                                </el-button>
                            </div>
                        </div>

                        <div
                            v-if="selectedNodeDetail.status === ACTION_STATUS.AWAITING_APPROVAL"
                            class="rounded-lg border border-amber-200 bg-amber-50 p-4"
                        >
                            <p class="text-sm font-semibold text-amber-900">分析节点正在等待人工审批</p>
                            <p class="mt-1 text-xs text-amber-700">请进入对应分析会话查看变更内容并完成审批。</p>
                            <el-button class="mt-3" type="warning" @click="openAnalysisSession">
                                打开审批会话
                            </el-button>
                        </div>

                        <!-- 执行结果 -->
                        <div v-if="selectedNodeDetail.finished || selectedNodeDetail.errorMessage">
                            <h4 class="text-sm font-semibold text-gray-800 mb-3">执行结果</h4>
                            <div class="bg-gray-50 rounded-lg p-4 border border-gray-200">
                                <div v-if="selectedNodeDetail.errorMessage" class="text-sm text-red-600">
                                    <Icon icon="mdi:alert-circle" class="inline mr-2" />
                                    <span class="font-medium">错误信息：</span>
                                    <p class="mt-1 whitespace-pre-wrap">{{ selectedNodeDetail.errorMessage }}</p>
                                </div>
                                <div
                                    v-else-if="selectedNodeDetail.finished"
                                    :class="selectedNodeDetail.status === ACTION_STATUS.SKIPPED ? 'text-sm text-gray-600' : 'text-sm text-green-600'"
                                >
                                    <Icon
                                        :icon="selectedNodeDetail.status === ACTION_STATUS.SKIPPED ? 'mdi:skip-next-circle' : 'mdi:check-circle'"
                                        class="inline mr-2"
                                    />
                                    <span class="font-medium">
                                        {{ selectedNodeDetail.status === ACTION_STATUS.SKIPPED ? '节点已跳过' : '执行成功' }}
                                    </span>
                                </div>
                            </div>
                        </div>

                        <!-- 配置参数 -->
                        <div v-if="selectedNodeConfigs">
                            <h4 class="text-sm font-semibold text-gray-800 mb-3 flex items-center justify-between">
                                <span>配置参数</span>
                                <el-button type="primary" link size="small" @click="toggleCollapse('configs')">
                                    <template #icon>
                                        <Icon :icon="collapsedState.configs ? 'mdi:chevron-down' : 'mdi:chevron-up'" />
                                    </template>
                                </el-button>
                            </h4>
                            <div v-show="!collapsedState.configs" class="bg-gray-50 rounded-lg p-4 border border-gray-200">
                                <pre class="text-xs overflow-x-auto"><code class="language-json" v-html="highlightJSON(selectedNodeConfigs)"></code></pre>
                            </div>
                        </div>

                        <!-- 输入数据 -->
                        <div v-if="selectedNodeDetail.inputs">
                            <h4 class="text-sm font-semibold text-gray-800 mb-3 flex items-center justify-between">
                                <span>输入数据</span>
                                <el-button type="primary" link size="small" @click="toggleCollapse('inputs')">
                                    <template #icon>
                                        <Icon :icon="collapsedState.inputs ? 'mdi:chevron-down' : 'mdi:chevron-up'" />
                                    </template>
                                </el-button>
                            </h4>
                            <div v-show="!collapsedState.inputs" class="bg-gray-50 rounded-lg p-4 border border-gray-200">
                                <pre class="text-xs overflow-x-auto"><code class="language-json" v-html="highlightJSON(selectedNodeDetail.inputs)"></code></pre>
                            </div>
                        </div>

                        <!-- 输出数据 -->
                        <div v-if="selectedNodeDetail.outputs">
                            <h4 class="text-sm font-semibold text-gray-800 mb-3 flex items-center justify-between">
                                <span>输出数据</span>
                                <el-button type="primary" link size="small" @click="toggleCollapse('outputs')">
                                    <template #icon>
                                        <Icon :icon="collapsedState.outputs ? 'mdi:chevron-down' : 'mdi:chevron-up'" />
                                    </template>
                                </el-button>
                            </h4>
                            <div v-show="!collapsedState.outputs" class="bg-gray-50 rounded-lg p-4 border border-gray-200">
                                <pre class="text-xs overflow-x-auto"><code class="language-json" v-html="highlightJSON(selectedNodeDetail.outputs)"></code></pre>
                            </div>
                        </div>

                        <!-- 执行日志 -->
                        <div>
                            <h4 class="text-sm font-semibold text-gray-800 mb-3">执行日志</h4>
                            <div class="grid grid-cols-4 gap-2 mb-3">
                                <el-select v-model="logFilters.level" clearable placeholder="全部级别" size="small">
                                    <el-option v-for="level in ['TRACE', 'DEBUG', 'INFO', 'WARNING', 'ERROR', 'FATAL']" :key="level" :label="level" :value="level" />
                                </el-select>
                                <el-select v-model="logFilters.source" clearable placeholder="全部来源" size="small">
                                    <el-option v-for="source in ['sdk', 'logging', 'stdout', 'stderr', 'exception', 'system', 'native', 'subflow', 'orchestrator']" :key="source" :label="source" :value="source" />
                                </el-select>
                                <el-select v-model="logFilters.componentRunId" clearable placeholder="全部组件" size="small">
                                    <el-option
                                        v-for="run in selectedNodeDetail.component_runs || []"
                                        :key="run.component_run_id"
                                        :label="getComponentName(run.component_id)"
                                        :value="run.component_run_id"
                                    />
                                </el-select>
                                <el-input v-model="logFilters.keyword" clearable placeholder="搜索日志" size="small" />
                            </div>
                            <div class="bg-gray-50 rounded-lg border border-gray-200 max-h-80 overflow-y-auto">
                                <button
                                    v-if="nodeLogState[selectedNodeId]?.previousCursor && selectedNodeLogs.length < 5000"
                                    type="button"
                                    class="w-full px-4 py-2 text-xs text-blue-600 hover:bg-blue-50 border-b border-gray-200 disabled:cursor-wait disabled:opacity-60"
                                    :disabled="isLoadingNodeLogs"
                                    @click="fetchNodeLogs(selectedNodeId, false, true)"
                                >
                                    <span class="inline-flex items-center justify-center gap-1">
                                        <Icon v-if="isLoadingNodeLogs" icon="mdi:loading" class="block animate-spin" />
                                        {{ isLoadingNodeLogs ? '加载中...' : '加载更早日志' }}
                                    </span>
                                </button>
                                <div
                                    v-if="isLoadingNodeLogs && selectedNodeLogs.length === 0"
                                    class="min-h-32 px-4 py-8 flex flex-col items-center justify-center text-center text-sm text-gray-400"
                                >
                                    <Icon icon="mdi:loading" class="block text-2xl text-blue-500 animate-spin mb-2" />
                                    <p>加载日志中...</p>
                                </div>
                                <template v-else>
                                    <div 
                                        v-for="(log, index) in selectedNodeLogs" 
                                        :key="log.event_id || index"
                                        class="px-4 py-2 border-b border-gray-200 last:border-b-0"
                                        :class="getLogLevelClass(log.level)"
                                    >
                                        <div class="flex items-start gap-2">
                                            <span class="text-xs text-gray-500 shrink-0">{{ formatLogTime(log.occurred_at) }}</span>
                                            <span class="text-xs font-medium shrink-0" :class="getLogLevelTextClass(log.level)">
                                                [{{ log.level.toUpperCase() }}]
                                            </span>
                                            <span class="text-xs text-gray-500 shrink-0">
                                                [{{ log.component_id ? getComponentName(log.component_id) : (log.logger || log.source) }}]
                                            </span>
                                            <span class="text-xs text-gray-700 flex-1 whitespace-pre-wrap break-all">{{ log.message }}<template v-if="log.exception">\n{{ log.exception }}</template></span>
                                            <el-tag
                                                v-if="log.truncated || log.fields?.truncated"
                                                size="small"
                                                type="warning"
                                                effect="plain"
                                                class="shrink-0"
                                            >
                                                已截断
                                            </el-tag>
                                            <el-tooltip content="复制日志内容" placement="top">
                                                <el-button
                                                    link
                                                    circle
                                                    size="small"
                                                    class="shrink-0"
                                                    aria-label="复制日志内容"
                                                    @click="copyLogContent(log)"
                                                >
                                                    <Icon icon="mdi:content-copy" />
                                                </el-button>
                                            </el-tooltip>
                                        </div>
                                        <details
                                            v-if="hasLogMetadata(log)"
                                            class="mt-1 ml-28 text-xs text-gray-600"
                                        >
                                            <summary class="cursor-pointer select-none text-slate-500 hover:text-slate-700">查看元数据</summary>
                                            <pre class="mt-1 max-h-36 overflow-auto rounded bg-slate-100 p-2 whitespace-pre-wrap break-all">{{ formatLogMetadata(log) }}</pre>
                                        </details>
                                    </div>
                                    <div v-if="!selectedNodeLogs || selectedNodeLogs.length === 0" class="px-4 py-8 text-center text-sm text-gray-400">
                                        暂无日志
                                    </div>
                                </template>
                            </div>
                        </div>
                    </div>
                </div>
                <div v-else class="flex-1 flex items-center justify-center text-gray-400">
                    <div class="text-center">
                        <Icon icon="mdi:information-outline" class="text-4xl mb-2" />
                        <p>请点击节点查看详细信息</p>
                    </div>
                </div>
            </div>
        </div>
        </template>
        <EmbeddedActionDetail
            v-model="embeddedDetailVisible"
            :parent-action-id="actionId"
            :node-id="selectedNodeId || ''"
        />
    </div>
</template>

<script setup>
import { ref, computed, onMounted, onUnmounted, watch, markRaw, h } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Icon } from '@iconify/vue'
import Header from "@/components/Header.vue"
import SimplePageHeader from "@/components/page-header/SimplePageHeader.vue"
import { VueFlow, useVueFlow } from "@vue-flow/core"
import { Background } from "@vue-flow/background"
import { Controls } from "@vue-flow/controls"
import GenericNode from "@/components/action/nodes/GenericNode.vue"
import SubflowNode from "@/components/action/nodes/SubflowNode.vue"
import UnsupportedNativeNode from "@/components/action/nodes/UnsupportedNativeNode.vue"
import { resolveNativeNodeRenderer } from "@/components/action/nodes/nativeNodeRendererRegistry"
import EmbeddedActionDetail from "@/views/action/EmbeddedActionDetail.vue"
import { actionApi } from '@/api/action'
import { useMobileViewport } from '@/composables/useMobileViewport'
import MobileSheet from '@/components/mobile/MobileSheet.vue'
import MobileActionBar from '@/components/mobile/MobileActionBar.vue'
import MobileActionCard from '@/components/action/mobile/MobileActionCard.vue'
import { useMobileActionOperations, getActionOperations, getActionOperationLabel } from '@/components/action/mobile/actionOperations'
import { PERM } from '@/utils/permissions'
import { hasPerm } from '@/utils/permissionKit'
import { rememberRecentVisit } from '@/stores/recentVisits'
import '@/components/action/mobile/mobile-action.css'
import { ElMessage } from 'element-plus'
import hljs from 'highlight.js/lib/core'
import json from 'highlight.js/lib/languages/json'
import 'highlight.js/styles/github.css'

hljs.registerLanguage('json', json)

import {
  normalizeDefaultValue,
  getDefaultData,
  formatDateTime,
  formatDuration,
  formatLogTime,
  getStatusText,
  getStatusTagType,
  getLogLevelClass,
  getLogLevelTextClass,
  ACTION_STATUS
} from '@/utils/action'
import { useSidebarResize } from '@/utils/action/useSidebarResize'
import { useVerticalResize } from '@/utils/action/useVerticalResize'

import '@vue-flow/core/dist/style.css'
import '@vue-flow/core/dist/theme-default.css'

const route = useRoute()
const router = useRouter()
const actionId = computed(() => route.params.id)
const { isMobile } = useMobileViewport()
const mobileNodeVisible = ref(false)
const mobileGraphVisible = ref(false)
const mobileNodeFilter = ref('all')
const mobileLoadError = ref('')
const mobileInitialLoading = ref(true)
const { busyId: mobileBusyId, operateAction } = useMobileActionOperations({
    onUpdated: () => updateActionData(),
    onCreated: id => router.push(`/action/${id}`)
})

const nodeTypeConfigs = ref([])
const loadingNodeConfigs = ref(false)
const loadingActionData = ref(false)
const componentNames = ref({})

const getComponentName = (componentId) => componentNames.value[componentId] || componentId

const fetchComponentNames = async () => {
    try {
        const response = await actionApi.getBaseComponents({ page: 1, page_size: 100 })
        const items = response.items || response.data?.items || []
        componentNames.value = Object.fromEntries(
            items.map(component => [component.id, component.name])
        )
    } catch (error) {
        console.error('获取基础组件名称失败:', error)
    }
}

const fetchNodeConfigs = async () => {
    loadingNodeConfigs.value = true
    try {
        const response = await actionApi.getNodes()
        if (response.code === 0) {
            const nodes = response.data || []
            nodeTypeConfigs.value = nodes.map(node => {
                const processedNode = { ...node }
                if (processedNode.handles) {
                    processedNode.handles = processedNode.handles.map(handle => ({
                        ...handle,
                        id: handle.id || handle.name
                    }))
                }
                if (processedNode.inputs) {
                    processedNode.inputs = processedNode.inputs.map(input => ({
                        ...input,
                        id: input.id || input.name
                    }))
                }
                return processedNode
            })
        } else {
            ElMessage.error(`获取节点配置失败: ${response.message}`)
            nodeTypeConfigs.value = []
        }
    } catch (error) {
        ElMessage.error('获取节点配置失败')
        nodeTypeConfigs.value = []
    } finally {
        loadingNodeConfigs.value = false
    }
}

const StatusAwareNode = {
    components: { GenericNode },
    props: ['id', 'data', 'selected'],
    setup(props) {
        const executionStatus = computed(() => props.data?.executionStatus || null)
        const nodeStatus = computed(() => executionStatus.value?.status || ACTION_STATUS.PENDING)
        const progress = computed(() => executionStatus.value?.progress || 0)
        const isSelected = computed(() => props.selected)
        const renderer = computed(() => {
            const config = props.data?.config || {}
            if (config.node_kind === 'encapsulated') return SubflowNode
            if (config.node_kind === 'backend_native') {
                return resolveNativeNodeRenderer(config) || UnsupportedNativeNode
            }
            return GenericNode
        })

        return () => {
            return h('div', {
                class: [
                    isSelected.value ? 'ring-2 ring-blue-500 ring-offset-2' : '',
                    'relative'
                ].filter(Boolean).join(' '),
            }, [
                h(renderer.value, {
                    id: props.id,
                    data: props.data,
                    disabled: true,
                    showHandle: true
                }),
                nodeStatus.value === ACTION_STATUS.RUNNING ? h('div', {
                    class: 'absolute bg-gradient-to-r from-green-500 via-emerald-400 to-green-500 transition-all duration-300 z-[1]',
                    style: { 
                        top: '12px',
                        left: '12px',
                        height: '2px',
                        width: `calc(${progress.value}% - 24px)`,
                        borderRadius: '2px'
                    }
                }) : null
            ])
        }
    }
}

const nodeTypes = computed(() => {
    const types = {}
    types['status-aware'] = markRaw(StatusAwareNode)
    nodeTypeConfigs.value.forEach(config => {
        types[config.id] = markRaw(StatusAwareNode)
        if (config.type) {
            types[config.type] = markRaw(StatusAwareNode)
        }
    })
    if (nodeTypeConfigs.value.length === 0) {
        types['crawler'] = markRaw(StatusAwareNode)
        types['construct'] = markRaw(StatusAwareNode)
    }
    return types
})

const elements = ref([])
const { setViewport, getNodes, fitView, getViewport } = useVueFlow()

const actionData = ref({
    id: '',
    name: '',
    description: '',
    status: ACTION_STATUS.PENDING,
    progress: 0,
    startTime: null,
    endTime: null,
    implementationPeriod: 0,
    debug: false,
    schedulingMode: 'barrier',
    resource: {},
    graph: {
        nodes: [],
        edges: [],
        viewport: { x: 0, y: 0, zoom: 1 }
    },
    node_details: {}
})

const mobileNodePriority = [ACTION_STATUS.FAILED, ACTION_STATUS.TIMEOUT, ACTION_STATUS.AWAITING_APPROVAL, ACTION_STATUS.PAUSED, ACTION_STATUS.RUNNING, ACTION_STATUS.WAITING, ACTION_STATUS.PARTIALLY_COMPLETED]
const mobileOperations = computed(() => getActionOperations(actionData.value.status, actionData.value.start_blocked_reason))
const mobileNodeRows = computed(() => {
    const ids = [...new Set([...(actionData.value.graph?.nodes || []).map(node => node.id), ...Object.keys(actionData.value.node_details || {})])]
    return ids.map(id => ({ id, detail: actionData.value.node_details[id] || { status: ACTION_STATUS.PENDING } }))
        .filter(node => mobileNodeFilter.value === 'all'
            || (mobileNodeFilter.value === 'running' ? node.detail.status === ACTION_STATUS.RUNNING
                : [ACTION_STATUS.FAILED, ACTION_STATUS.TIMEOUT, ACTION_STATUS.AWAITING_APPROVAL, ACTION_STATUS.PAUSED, ACTION_STATUS.PARTIALLY_COMPLETED].includes(node.detail.status)))
        .sort((left, right) => (mobileNodePriority.indexOf(left.detail.status) < 0 ? 99 : mobileNodePriority.indexOf(left.detail.status))
            - (mobileNodePriority.indexOf(right.detail.status) < 0 ? 99 : mobileNodePriority.indexOf(right.detail.status)))
})

const selectedNodeId = ref(null)
const embeddedDetailVisible = ref(false)

// 统一管理折叠状态
const collapsedState = ref({
  actionInfo: false,
  nodeDetail: false,
  configs: false,
  inputs: false,
  outputs: false
})

const nodeLogs = ref({})
const loadingNodeLogs = ref({})
const nodeLogState = ref({})
const nodeLogRequests = new Map()
const logFilters = ref({ level: '', source: '', componentRunId: '', keyword: '' })

const nodeDetailExpanded = computed(() => {
    return selectedNodeId.value !== null && !collapsedState.value.nodeDetail
})

const selectedNodeDetail = computed(() => {
    if (!selectedNodeId.value) return null
    return actionData.value.node_details[selectedNodeId.value] || null
})

const selectedNodeConfigs = computed(() => {
    if (!selectedNodeId.value || !actionData.value.graph?.nodes) return null
    const node = actionData.value.graph.nodes.find(n => n.id === selectedNodeId.value)
    return node?.data?.form_data || null
})

const canReadAnalysisSession = computed(() => hasPerm(PERM.pages.agent.analysis.access) && hasPerm(PERM.operations.agent.session.read))

const openAnalysisSession = () => {
    if (!canReadAnalysisSession.value) return
    const state = selectedNodeDetail.value?.extension_state || {}
    if (!state.session_id) {
        ElMessage.warning('分析会话尚未创建或已不可用')
        return
    }
    router.push({
        name: 'agent-analysis-detail',
        params: { sessionId: state.session_id },
        query: state.agent_id ? { agent_id: state.agent_id } : {}
    })
}

const selectedNodeLogs = computed(() => {
    if (!selectedNodeId.value) return []
    return nodeLogs.value[selectedNodeId.value] || []
})

const hasLogMetadata = log => (
    Boolean(log?.truncated)
    || Object.keys(log?.fields || {}).length > 0
)

const formatLogMetadata = log => JSON.stringify({
    ...(log?.fields || {}),
    ...(log?.truncated ? { truncated: true } : {})
}, null, 2)

const copyLogContent = async log => {
    const content = [log?.message, log?.exception].filter(Boolean).join('\n')
    try {
        if (!globalThis.navigator?.clipboard?.writeText) {
            throw new Error('当前环境不支持剪贴板 API')
        }
        await globalThis.navigator.clipboard.writeText(content)
        ElMessage.success('日志内容已复制')
    } catch {
        ElMessage.error('复制失败，请手动选择日志内容')
    }
}

const isLoadingNodeLogs = computed(() => {
    if (!selectedNodeId.value) return false
    return loadingNodeLogs.value[selectedNodeId.value] || false
})

const executingNodes = computed(() => {
    if (!actionData.value.node_details) return []
    return Object.keys(actionData.value.node_details)
        .filter(nodeId => actionData.value.node_details[nodeId]?.status === ACTION_STATUS.RUNNING)
})

// 右侧边栏调整
const { 
    sidebarWidth: rightSidebarWidth, 
    isResizing: isRightResizing, 
    startResize: startRightResize 
} = useSidebarResize(400, 300, 800, 'right')

// 节点详情栏高度调整
const maxNodeDetailHeight = Math.max(220, Math.min(800, window.innerHeight - 220))
const {
    height: nodeDetailHeight,
    isResizing: isNodeDetailResizing,
    startResize: startNodeDetailResize
} = useVerticalResize(Math.min(400, maxNodeDetailHeight), 220, maxNodeDetailHeight)

const fetchNodeLogs = async (nodeId, reset = false, loadOlder = false, silent = false) => {
    const requestedActionId = actionId.value
    const pendingRequest = nodeLogRequests.get(nodeId)
    if (pendingRequest) {
        // 后台增量请求未结束时，显式筛选或向前翻页需要排队，不能被悄悄丢弃。
        if (!reset && !loadOlder) return pendingRequest
        try {
            await pendingRequest
        } catch {
            // 前一个后台请求失败不应阻止用户发起新的显式查询。
        }
    }
    if (requestedActionId !== actionId.value || !actionPageActive) return false
    const detail = actionData.value.node_details[nodeId]
    if (!detail?.node_instance_id) return false
    if (reset) {
        nodeLogs.value[nodeId] = []
        nodeLogState.value[nodeId] = {
            cursor: null,
            previousCursor: null,
            terminalFetched: false
        }
    }
    const state = nodeLogState.value[nodeId] || {
        cursor: null,
        previousCursor: null,
        terminalFetched: false
    }
    if (!silent) loadingNodeLogs.value[nodeId] = true
    const request = (async () => {
        const params = { limit: 200 }
        if (loadOlder && state.previousCursor) params.before_cursor = state.previousCursor
        else if (state.cursor) params.cursor = state.cursor
        if (logFilters.value.level) params.levels = logFilters.value.level
        if (logFilters.value.source) params.sources = logFilters.value.source
        if (logFilters.value.componentRunId) params.component_run_id = logFilters.value.componentRunId
        if (logFilters.value.keyword) params.keyword = logFilters.value.keyword
        const response = await actionApi.getNodeLogs(detail.node_instance_id, params)
        if (requestedActionId !== actionId.value || !actionPageActive) return false
        if (response.code !== 0) return false
        const page = response.data || {}
        const existing = nodeLogs.value[nodeId] || []
        const known = new Set(existing.map(item => item.event_id))
        const added = (page.items || []).filter(item => !known.has(item.event_id))
        nodeLogs.value[nodeId] = (
            loadOlder ? [...added, ...existing] : [...existing, ...added]
        ).slice(-5000)
        nodeLogState.value[nodeId] = {
            ...state,
            cursor: loadOlder ? state.cursor : (page.next_cursor || state.cursor),
            previousCursor: (
                loadOlder || !state.cursor
                    ? (page.previous_cursor || null)
                    : state.previousCursor
            )
        }
        return true
    })()
    nodeLogRequests.set(nodeId, request)
    try {
        return await request
    } catch (error) {
        console.error('获取节点日志失败:', error)
        return false
    } finally {
        if (nodeLogRequests.get(nodeId) === request) nodeLogRequests.delete(nodeId)
        if (!silent && requestedActionId === actionId.value) loadingNodeLogs.value[nodeId] = false
    }
}

const handleNodeClick = (event) => {
    const nodeId = event.node.id
    selectedNodeId.value = nodeId
    collapsedState.value.nodeDetail = false
    
    if (!nodeLogState.value[nodeId]) {
        fetchNodeLogs(nodeId)
    }
}

const handlePaneClick = () => {
    selectedNodeId.value = null
}

/**
 * 统一的折叠状态切换方法
 * @param {string} key - 要切换的折叠状态键名
 */
const toggleCollapse = (key) => {
    collapsedState.value[key] = !collapsedState.value[key]
}

const scrollToNode = (nodeId) => {
    const nodes = getNodes.value
    const node = nodes.find(n => n.id === nodeId)
    if (node) {
        selectedNodeId.value = nodeId
        collapsedState.value.nodeDetail = false
    }
}

const getNodeName = (nodeId) => {
    const node = elements.value.find(el => el.id === nodeId && !el.source)
    return node?.data?.config?.name || nodeId
}

const highlightJSON = (obj) => {
    if (!obj) return '无'
    try {
        const jsonString = JSON.stringify(obj, null, 2)
        const highlighted = hljs.highlight(jsonString, { language: 'json' })
        return highlighted.value
    } catch {
        return String(obj)
    }
}


const loadActionData = async () => {
    const requestedId = actionId.value
    mobileLoadError.value = ''
    loadingActionData.value = true
    try {
        const response = await actionApi.getActionDetail(requestedId)
        if (requestedId !== actionId.value || !actionPageActive || route.name !== 'action-detail') return
        if (response.code !== 0) {
            mobileLoadError.value = response.message || '获取行动详情失败，请重试'
            ElMessage.error(`获取行动详情失败: ${response.message || '未知错误'}`)
            return
        }
        
        const apiData = response.data
        if (!apiData) {
            mobileLoadError.value = '行动详情为空，请刷新重试'
            ElMessage.error('获取行动详情失败: 数据为空')
            return
        }
        
        const transformedData = {
            id: apiData.id,
            name: apiData.name || '',
            description: apiData.description || '',
            status: apiData.status || ACTION_STATUS.PENDING,
            start_blocked_reason: apiData.start_blocked_reason,
            duration: apiData.duration || 0,
            progress: apiData.progress || 0,
            startTime: apiData.start_at || null,
            endTime: apiData.finished_at || null,
            implementationPeriod: apiData.implementation_period ?? 0,
            debug: Boolean(apiData.debug),
            schedulingMode: apiData.scheduling_mode === 'streaming' ? 'streaming' : 'barrier',
            resource: apiData.resource || {},
            graph: apiData.graph || {
                nodes: [],
                edges: [],
                viewport: { x: 0, y: 0, zoom: 1 }
            },
            node_details: Object.fromEntries(
                Object.entries(apiData.node_details || {}).map(([nodeId, detail]) => [
                    nodeId,
                    {
                        ...detail,
                        startTime: detail.start_at || null,
                        endTime: detail.finished_at || null,
                        errorMessage: detail.error_message || null,
                        finished: [
                            ACTION_STATUS.COMPLETED,
                            ACTION_STATUS.FAILED,
                            ACTION_STATUS.CANCELLED,
                            ACTION_STATUS.TIMEOUT,
                            ACTION_STATUS.SKIPPED
                        ].includes(detail.status)
                    }
                ])
            )
        }
        
        actionData.value = transformedData
        rememberRecentVisit(route, transformedData.name || '行动详情')
    /**
     * 旧行动没有定义快照时，通过表单字段匹配最接近的历史节点配置。
     *
     * @param {Object} formData - 表单数据对象
     * @param {string} nodeType - 节点类型
     * @returns {Object|null} 最匹配的节点配置，如果没有找到则返回null
     */
    const findNodeConfigByFormData = (formData, nodeType) => {
        if (!formData || !nodeTypeConfigs.value.length) return null
        
        const formDataKeys = Object.keys(formData)
        if (formDataKeys.length === 0) return null
        
        // 获取候选节点配置（相同类型的所有配置）
        const candidates = nodeTypeConfigs.value.filter(c => c.type === nodeType)
        if (candidates.length === 0) return null
        
        // 查找最佳匹配：formData的key和inputs的name匹配最多的配置
        let bestMatch = null
        let maxMatchCount = 0
        
        for (const candidate of candidates) {
            const matchCount = calculateMatchScore(formDataKeys, candidate)
            
            if (matchCount > maxMatchCount) {
                maxMatchCount = matchCount
                bestMatch = candidate
            }
        }
        
        return maxMatchCount > 0 ? bestMatch : null
    }
    
    /**
     * 计算formData的key和节点配置的inputs的匹配分数
     */
    const calculateMatchScore = (formDataKeys, config) => {
        if (!config.inputs || config.inputs.length === 0) return 0
        
        const inputNames = config.inputs
            .map(input => input.name || input.id)
            .filter(Boolean)
        
        return formDataKeys.filter(key => inputNames.includes(key)).length
    }
    
    const processedNodes = transformedData.graph.nodes.map(node => {
        const nodeDetail = transformedData.node_details[node.id]
        let config = nodeDetail?.definition || null
        
        if (node.data?.definition_id) {
            config = nodeTypeConfigs.value.find(c => c.id === node.data.definition_id)
        }
        if (!config) {
            config = nodeTypeConfigs.value.find(c => c.id === node.type)
        }
        if (!config && node.data?.form_data) {
            config = findNodeConfigByFormData(node.data.form_data, node.type)
        }
        if (!config) {
            config = nodeTypeConfigs.value.find(c => c.type === node.type)
        }
        
        if (!config) {
            const fallbackConfig = {
                id: node.type,
                name: node.data?.definition_id || node.type,
                type: node.type,
                description: '节点配置未找到',
                inputs: [],
                handles: []
            }
            config = fallbackConfig
        }
        
        config = {
            ...config,
            node_kind: nodeDetail?.node_kind || config.node_kind,
            execution: {
                ...(config.execution || {}),
                driver: nodeDetail?.driver || config.execution?.driver,
                handler: nodeDetail?.handler || config.execution?.handler
            }
        }
        const nodeData = getDefaultData(config)
        if (nodeDetail) {
            nodeData.executionStatus = {
                status: nodeDetail.status,
                progress: nodeDetail.progress || 0,
                startTime: nodeDetail.startTime,
                endTime: nodeDetail.endTime
            }
        } else {
            nodeData.executionStatus = null
        }
        
        if (config.inputs) {
            config.inputs.forEach(input => {
                const formDataValue = node.data.form_data?.[input.name]
                if (formDataValue !== undefined && formDataValue !== null) {
                    nodeData[input.id] = normalizeDefaultValue(input.type, formDataValue)
                }
            })
        }
        
        return {
            id: node.id,
            type: 'status-aware',
            position: node.position,
            data: nodeData,
            selected: false
        }
    })
    
    /**
     * 查找节点的handle配置
     */
    const findHandle = (node, handleId) => {
        return node?.data?.config?.handles?.find(h => h.id === handleId)
    }
    
    /**
     * 根据handle名称和位置查找匹配的handle
     */
    const findHandleByNameAndPosition = (node, handleName, position) => {
        return node?.data?.config?.handles?.find(h => 
            h.handle_name === handleName && h.position === position
        )
    }
    
    /**
     * 解析并修复边缘的handle连接
     * 如果handle ID不匹配，尝试通过handle名称来查找正确的handle
     */
    const resolveEdgeHandles = (edge, sourceNode, targetNode) => {
        let finalSourceHandle = edge.sourceHandle || null
        let finalTargetHandle = edge.targetHandle || null
        let edgeColor = '#909399'
        
        // 查找source handle
        let sourceHandle = findHandle(sourceNode, edge.sourceHandle)
        
        // 如果source handle不存在，尝试通过target handle来匹配
        if (!sourceHandle && targetNode) {
            const targetHandle = findHandle(targetNode, edge.targetHandle)
            if (targetHandle) {
                sourceHandle = findHandleByNameAndPosition(
                    sourceNode, 
                    targetHandle.handle_name, 
                    'right'
                )
                if (sourceHandle) {
                    finalSourceHandle = sourceHandle.id
                }
            }
        }
        
        // 获取边缘颜色
        if (sourceHandle) {
            edgeColor = sourceHandle.color || '#909399'
        }
        
        // 查找target handle
        let targetHandle = findHandle(targetNode, edge.targetHandle)
        
        // 如果target handle不存在，尝试通过source handle来匹配
        if (!targetHandle && sourceNode && sourceHandle) {
            targetHandle = findHandleByNameAndPosition(
                targetNode,
                sourceHandle.handle_name,
                'left'
            )
            if (targetHandle) {
                finalTargetHandle = targetHandle.id
            }
        }
        
        return {
            sourceHandle: finalSourceHandle,
            targetHandle: finalTargetHandle,
            color: edgeColor
        }
    }
    
    const processedEdges = transformedData.graph.edges.map(edge => {
        const sourceNode = processedNodes.find(n => n.id === edge.source)
        const targetNode = processedNodes.find(n => n.id === edge.target)
        
        const { sourceHandle, targetHandle, color } = resolveEdgeHandles(
            edge,
            sourceNode,
            targetNode
        )
        
        return {
            id: edge.id,
            source: edge.source,
            sourceHandle,
            target: edge.target,
            targetHandle,
            style: {
                stroke: color,
                strokeWidth: 3
            }
        }
    })
    
    elements.value = [...processedNodes, ...processedEdges]
    
    if (!isMobile.value && transformedData.graph.viewport) {
        setViewport(transformedData.graph.viewport)
    } else if (!isMobile.value) {
        setTimeout(() => {
            if (actionPageActive) fitView()
        }, 100)
    }
    } catch (error) {
        if (requestedId === actionId.value && actionPageActive) mobileLoadError.value = '获取行动详情失败，请稍后重试'
        console.error('获取行动详情失败:', error)
        ElMessage.error('获取行动详情失败，请稍后重试')
    } finally {
        if (requestedId === actionId.value) {
            loadingActionData.value = false
            mobileInitialLoading.value = false
        }
    }
}

const updateActionData = async () => {
    const requestedId = actionId.value
    try {
        const response = await actionApi.getActionDetail(requestedId)
        if (requestedId !== actionId.value || !actionPageActive) return
        if (response.code !== 0) {
            return
        }
        
        const apiData = response.data
        if (!apiData) {
            return
        }
        
        const transformedNodeDetails = Object.fromEntries(
            Object.entries(apiData.node_details || {}).map(([nodeId, detail]) => [
                nodeId,
                {
                    ...detail,
                    startTime: detail.start_at || null,
                    endTime: detail.finished_at || null,
                    errorMessage: detail.error_message || null,
                    finished: [
                        ACTION_STATUS.COMPLETED,
                        ACTION_STATUS.FAILED,
                        ACTION_STATUS.CANCELLED,
                        ACTION_STATUS.TIMEOUT,
                        ACTION_STATUS.SKIPPED
                    ].includes(detail.status)
                }
            ])
        )
        
        actionData.value.status = apiData.status || ACTION_STATUS.PENDING
        actionData.value.progress = apiData.progress || 0
        actionData.value.duration = apiData.duration || 0
        actionData.value.startTime = apiData.start_at || null
        actionData.value.endTime = apiData.finished_at || null
        actionData.value.debug = Boolean(apiData.debug)
        if (apiData.scheduling_mode) {
            actionData.value.schedulingMode = apiData.scheduling_mode === 'streaming' ? 'streaming' : 'barrier'
        }
        actionData.value.node_details = transformedNodeDetails
        
        elements.value.forEach(el => {
            if (el.id && !el.source && transformedNodeDetails[el.id] && el.data) {
                const nodeDetail = transformedNodeDetails[el.id]
                el.data.executionStatus = {
                    status: nodeDetail.status,
                    progress: nodeDetail.progress || 0,
                    startTime: nodeDetail.startTime,
                    endTime: nodeDetail.endTime
                }
            }
        })
        const selectedId = selectedNodeId.value
        const selectedDetail = selectedId ? transformedNodeDetails[selectedId] : null
        if (selectedDetail?.status === ACTION_STATUS.RUNNING) {
            await fetchNodeLogs(selectedId, false, false, true)
        } else if (
            selectedDetail?.finished &&
            !nodeLogState.value[selectedId]?.terminalFetched
        ) {
            const fetched = await fetchNodeLogs(selectedId, false, false, true)
            if (fetched) {
                nodeLogState.value[selectedId] = {
                    ...(nodeLogState.value[selectedId] || {}),
                    terminalFetched: true
                }
            }
        }
    } catch (error) {
        console.error('更新行动详情失败:', error)
    }
}

let pollingInterval = null
let actionPageActive = true

const startPolling = () => {
    if (pollingInterval || !actionPageActive) return
    
    pollingInterval = setInterval(async () => {
        if (document.hidden) return
        if (loadingActionData.value) return
        
        await updateActionData()
    }, 1500)
}

const stopPolling = () => {
    if (pollingInterval) {
        clearInterval(pollingInterval)
        pollingInterval = null
    }
}

const handleVisibilityChange = () => {
    if (document.hidden) {
        stopPolling()
    } else {
        startPolling()
    }
}

watch(selectedNodeId, (newId) => {
    elements.value.forEach(el => {
        if (el.id && !el.source) {
            el.selected = el.id === newId
        }
    })
})

let logFilterTimer = null
watch(
    () => ({ ...logFilters.value }),
    () => {
        clearTimeout(logFilterTimer)
        logFilterTimer = setTimeout(() => {
            if (selectedNodeId.value) fetchNodeLogs(selectedNodeId.value, true)
        }, 300)
    },
    { deep: true }
)

onMounted(async () => {
    await Promise.all([fetchNodeConfigs(), fetchComponentNames()])
    if (!actionPageActive) return
    await loadActionData()
    if (!actionPageActive) return
    startPolling()
    document.addEventListener('visibilitychange', handleVisibilityChange)
})

onUnmounted(() => {
    actionPageActive = false
    stopPolling()
    clearTimeout(logFilterTimer)
    document.removeEventListener('visibilitychange', handleVisibilityChange)
})

watch(actionId, async (id, previousId) => {
    if (!id || !previousId || id === previousId || route.name !== 'action-detail') return
    stopPolling()
    mobileNodeVisible.value = false
    mobileGraphVisible.value = false
    selectedNodeId.value = null
    mobileInitialLoading.value = true
    actionData.value.id = ''
    elements.value = []
    nodeLogs.value = {}
    nodeLogState.value = {}
    loadingNodeLogs.value = {}
    nodeLogRequests.clear()
    await loadActionData()
    startPolling()
})
</script>

<style scoped>
:deep(.vue-flow__node) {
    cursor: pointer;
}
.mobile-node-filters { display: flex; gap: 8px; }
.mobile-node-filters button { min-height: 44px; flex: 1; padding: 8px; border: 1px solid #e2e8f0; border-radius: 10px; background: #fff; color: #475569; font-size: 14px; }
.mobile-node-filters button.active { color: #2563eb; background: #eff6ff; border-color: #93c5fd; }
.mobile-node-card { padding: 16px; border: 1px solid #e2e8f0; border-radius: 14px; background: #fff; text-align: left; }
.mobile-node-card > div { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
.mobile-node-card strong { min-width: 0; font-size: 15px; color: #0f172a; overflow-wrap: anywhere; }
.mobile-node-card p { margin-top: 8px; color: #64748b; font-size: 13px; line-height: 1.65; overflow-wrap: anywhere; }
.mobile-node-card p.mobile-node-error { color: #b91c1c; }
.mobile-action-info { padding: 16px; border-radius: 14px; background: #fff; color: #475569; font-size: 13px; }
.mobile-action-info summary { min-height: 44px; display: flex; align-items: center; font-size: 15px; font-weight: 600; color: #0f172a; cursor: pointer; }
.mobile-action-info p { margin: 8px 0; overflow-wrap: anywhere; }
.mobile-node-panel { display: flex; flex-direction: column; align-items: stretch; gap: 12px; }
.mobile-node-panel > .el-tag { align-self: flex-start; }
.mobile-node-panel :deep(.el-select__wrapper) { min-height: 44px; }
.mobile-node-panel pre { padding: 12px; background: #f8fafc; border-radius: 8px; }
.mobile-node-log-filters { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.mobile-node-logs { max-height: 55dvh; overflow-y: auto; }
.mobile-node-logs article { padding: 10px; border-bottom: 1px solid #e2e8f0; }
.mobile-node-logs article > div { display: flex; align-items: center; gap: 8px; font-size: 12px; }
.mobile-node-logs article :deep(.el-button) { margin-left: auto; min-width: 44px; }
.mobile-node-logs p { font-size: 12px; line-height: 1.75; white-space: pre-wrap; overflow-wrap: anywhere; }
.mobile-action-graph { height: 65dvh; min-height: 280px; }
.mobile-action-loading { padding: 28px 0; text-align: center; }
.mobile-action-loading p { margin: 20px 0; color: #64748b; font-size: 14px; }
</style>

