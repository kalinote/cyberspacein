<template>
    <div>
        <Header />
        <MobilePlatformDetail v-if="isMobile" :platform="platformView" :files="platformFiles" :loading="detailLoading" :error="detailError"
            :range="currentRange" :buckets="mobileTrendBuckets" :trend-loading="platformTrendLoading" :trend-error="trendError" :daily="trendDailyDisplay" :change="trendChangeDisplay"
            :intelligence="relatedIntelligence" :intelligence-loading="intelligenceLoading" :intelligence-error="intelligenceError" :sort="intelligenceSortBy" :page="intelligenceCurrentPage" :page-size="intelligencePageSize" :total="intelligenceTotalResults"
            @retry="loadPlatformDetail" @range-change="currentRange = $event; onTrendRangeChange()" @retry-trend="fetchPlatformNewDataStatus" @retry-intelligence="loadRelatedIntelligence" @sort-change="intelligenceSortBy = $event" @page-change="intelligenceCurrentPage = $event" @highlight="toggleHighlight" />
        <el-empty v-else-if="detailError" :description="detailError" />
        <template v-else>
        <!-- 顶部标题区域 -->
        <DetailPageHeader
            :title="platformDetail.name"
            :subtitle="platformDetail.uuid"
            :logo="getCosUrl(platformView.logo)"
            :tags="[
                { text: platformDetail.status, type: getStatusType(platformDetail.status) },
                { text: isMessage ? '消息' : platformDetail.type, type: 'primary' },
                { text: platformDetail.netType, type: 'primary' }
            ]"
            :links="platformDetail.url ? [
                { text: '访问平台', url: platformDetail.url, icon: 'mdi:open-in-new' }
            ] : []"
        />

        <div v-if="platformDetail.uuid && !detailLoading && hasPerm(PERM.operations.content.platform.credential)" class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 mt-5">
            <CredentialManager :key="platformDetail.uuid" :resource-id="platformDetail.uuid" :name="platformDetail.name" />
        </div>

        <div v-if="platformFiles.length" class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 my-3">
            <RelatedFiles compact label="平台文件" :items="platformFiles" />
        </div>
        <!-- 统计信息卡片 -->
        <section v-if="isMessage && platformDetail.messageStats" class="py-7 bg-white" aria-label="当前可见会话统计">
            <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 grid grid-cols-4 gap-4">
                <div v-for="card in chatCards" :key="card.label"
                    class="rounded-xl p-5 border border-gray-200 flex items-center gap-4 shadow-sm">
                    <Icon :icon="card.icon" class="text-xl text-blue-600 bg-blue-50 w-10 h-10 p-2 rounded-xl shrink-0"/>
                    <div><p class="text-sm text-gray-500">{{ card.label }}</p>
                        <p class="text-2xl font-bold text-gray-900">{{ card.value?.toLocaleString() ?? '—' }}</p>
                    </div>
                </div>
            </div>
        </section>
        <section v-else-if="platformDetail.uuid && !detailLoading && !isMessage" class="py-8 bg-white">
            <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
                <div class="grid grid-cols-1 md:grid-cols-4 gap-6">
                    <div
                        class="bg-linear-to-br from-blue-50 to-white rounded-xl p-5 shadow-sm border border-gray-100 flex items-center space-x-4">
                        <div class="w-12 h-12 bg-blue-100 rounded-xl flex items-center justify-center">
                            <Icon icon="mdi:database" class="text-blue-600 text-2xl" />
                        </div>
                        <div>
                            <p class="text-sm text-gray-500">数据总量</p>
                            <p class="text-2xl font-bold text-gray-900">
                                {{ statistics.totalData.toLocaleString() }}
                            </p>
                        </div>
                    </div>

                    <div
                        class="bg-linear-to-br from-green-50 to-white rounded-xl p-5 shadow-sm border border-gray-100 flex items-center space-x-4">
                        <div class="w-12 h-12 bg-green-100 rounded-xl flex items-center justify-center">
                            <Icon icon="mdi:run" class="text-green-600 text-2xl" />
                        </div>
                        <div>
                            <p class="text-sm text-gray-500">相关行动</p>
                            <p class="text-2xl font-bold text-gray-900">
                                {{ statistics.related_actions.toLocaleString() }}
                            </p>
                        </div>
                    </div>

                    <div
                        class="bg-linear-to-br from-amber-50 to-white rounded-xl p-5 shadow-sm border border-gray-100 flex items-center space-x-4">
                        <div class="w-12 h-12 bg-amber-100 rounded-xl flex items-center justify-center">
                            <Icon icon="mdi:clock-outline" class="text-amber-600 text-2xl" />
                        </div>
                        <div>
                            <p class="text-sm text-gray-500">最后更新</p>
                            <p class="text-lg font-bold text-gray-900">
                                {{ statistics.lastUpdate }}
                            </p>
                        </div>
                    </div>

                    <div
                        class="bg-linear-to-br from-purple-50 to-white rounded-xl p-5 shadow-sm border border-gray-100 flex items-center space-x-4">
                        <div class="w-12 h-12 bg-purple-100 rounded-xl flex items-center justify-center">
                            <Icon icon="mdi:trending-up" class="text-purple-600 text-2xl" />
                        </div>
                        <div>
                            <p class="text-sm text-gray-500">今日新增</p>
                            <p class="text-2xl font-bold text-gray-900">
                                {{ statistics.todayNew.toLocaleString() }}
                            </p>
                        </div>
                    </div>
                </div>
            </div>
        </section>

        <!-- 平台详细信息 -->
        <section class="py-12 bg-gray-50">
            <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
                <div class="grid grid-cols-1 lg:grid-cols-3 gap-8">
                    <!-- 左侧：基本信息 -->
                    <div class="lg:col-span-2 space-y-6">
                        <!-- 平台描述 -->
                        <div class="bg-white rounded-xl shadow-sm border border-gray-200 p-6">
                            <h2 class="text-2xl font-bold text-gray-900 mb-4 flex items-center">
                                <Icon icon="mdi:information" class="text-blue-600 mr-2" />
                                平台<span class="text-blue-500">简介</span>
                            </h2>
                            <p class="text-gray-600 leading-relaxed">
                                {{ platformDetail.description }}
                            </p>
                        </div>

                        <!-- 新增数据趋势 -->
                        <div
                            v-loading="platformTrendLoading"
                            class="bg-white rounded-xl p-6 shadow-sm border border-gray-200"
                        >
                            <div class="flex justify-between items-center mb-4">
                                <h2 class="text-xl font-bold text-gray-900">
                                    新增数据<span class="text-blue-500">趋势</span>
                                </h2>
                                <el-radio-group v-model="currentRange" @change="onTrendRangeChange" size="small">
                                    <el-radio-button label="trend30d">30天</el-radio-button>
                                    <el-radio-button label="trend90d">90天</el-radio-button>
                                    <el-radio-button label="trend1y">1年</el-radio-button>
                                </el-radio-group>
                            </div>
                            <div class="h-60">
                                <div id="platform-detail-trend-chart" class="w-full h-full"></div>
                            </div>
                            <div
                                class="grid grid-cols-2 gap-4 mt-3 pt-3 border-t border-gray-100"
                            >
                                <div class="text-center">
                                    <p class="text-sm text-gray-500">首尾变化率</p>
                                    <p
                                        class="text-2xl font-bold"
                                        :class="trendChangeRateClass"
                                    >
                                        {{ trendChangeDisplay }}
                                    </p>
                                </div>
                                <div class="text-center">
                                    <p class="text-sm text-gray-500">日均数量</p>
                                    <p class="text-2xl font-bold text-gray-900">
                                        {{ trendDailyDisplay }}
                                    </p>
                                </div>
                            </div>
                        </div>

                        <!-- 分类统计 -->
                        <div v-if="platformDetail.uuid && !isMessage" class="bg-white rounded-xl shadow-sm border border-gray-200 overflow-hidden">
                            <div class="p-6">
                                <h2 class="text-xl font-bold text-gray-900 mb-4">
                                    数据<span class="text-blue-500">分类统计</span>
                                </h2>
                                <div class="space-y-4">
                                    <div v-for="category in categoryStats" :key="category.name"
                                        class="flex items-center justify-between p-4 bg-gray-50 rounded-lg">
                                        <div class="flex items-center space-x-3">
                                            <div :class="['w-3 h-3 rounded-full', category.color]"></div>
                                            <span class="font-medium text-gray-900">{{
                                                category.name
                                            }}</span>
                                        </div>
                                        <div class="flex items-center space-x-4">
                                            <span class="text-gray-600">{{ category.count.toLocaleString() }}条</span>
                                            <span class="text-sm text-gray-500">{{ category.percentage }}%</span>
                                        </div>
                                    </div>
                                </div>
                            </div>
                        </div>
                    </div>

                    <!-- 右侧：详细信息 -->
                    <div class="space-y-6">
                        <!-- 操作按钮 -->
                        <div v-if="isMessage" class="bg-white rounded-xl shadow-sm border border-gray-200 p-6">
                            <h3 class="text-lg font-bold text-gray-900 mb-3">会话记录</h3>
                            <p v-if="platformDetail.messageStats?.latest" class="text-sm text-gray-600 mb-4">最新消息 · {{ formatDateTime(platformDetail.messageStats.latest) }}</p>
                            <div v-if="canSearchMessages" class="flex flex-col gap-3">
                                <router-link v-for="(label,role) in { conversation:'浏览群组与频道', message:'检索消息' }" :key="role"
                                    :to="{ path:'/search', query:{ platform:platformDetail.name, role } }"
                                    class="block text-blue-600 bg-blue-50 rounded-lg py-3 px-4">{{ label }} ›</router-link>
                            </div>
                            <p v-else class="text-gray-500">暂无会话检索权限</p>
                        </div>
                        <div v-else-if="platformDetail.uuid && !detailLoading" class="bg-white rounded-xl shadow-sm border border-gray-200 p-6">
                            <h3 class="text-lg font-bold text-gray-900 mb-4">
                                快速<span class="text-blue-500">操作</span>
                            </h3>
                            <div class="space-y-3">
                                <button @click="refreshData"
                                    class="w-full bg-blue-500 hover:bg-blue-600 text-white py-3 rounded-lg font-medium transition-colors flex items-center justify-center space-x-2">
                                    <Icon icon="mdi:spider" />
                                    <span>执行常规采集</span>
                                </button>
                                <button @click="exportData"
                                    class="w-full border-2 border-blue-200 text-blue-600 py-3 rounded-lg font-medium hover:bg-blue-50 transition-colors flex items-center justify-center space-x-2">
                                    <Icon icon="mdi:download" />
                                    <span>导出数据</span>
                                </button>
                                <button @click="configurePlatform"
                                    class="w-full border-2 border-gray-200 text-gray-600 py-3 rounded-lg font-medium hover:bg-gray-50 transition-colors flex items-center justify-center space-x-2">
                                    <Icon icon="mdi:cog" />
                                    <span>配置平台</span>
                                </button>
                            </div>
                        </div>

                        <!-- 平台属性 -->
                        <div class="bg-white rounded-xl shadow-sm border border-gray-200 p-6">
                            <h3 class="text-lg font-bold text-gray-900 mb-4">
                                平台<span class="text-blue-500">属性</span>
                            </h3>
                            <div class="space-y-4">
                                <div>
                                    <p class="text-sm text-gray-500 mb-1">平台类型</p>
                                    <p class="font-medium text-gray-900">
                                        {{ isMessage ? '消息' : platformDetail.type }}
                                    </p>
                                </div>
                                <div>
                                    <p class="text-sm text-gray-500 mb-1">分类</p>
                                    <p class="font-medium text-gray-900">
                                        {{ platformDetail.category }}
                                    </p>
                                </div>
                                <div>
                                    <p class="text-sm text-gray-500 mb-1">子分类</p>
                                    <p class="font-medium text-gray-900">
                                        {{ platformDetail.subCategory }}
                                    </p>
                                </div>
                                <div>
                                    <p class="text-sm text-gray-500 mb-1">创建时间</p>
                                    <p class="font-medium text-gray-900">
                                        {{ platformDetail.createdAt }}
                                    </p>
                                </div>
                                <div>
                                    <p class="text-sm text-gray-500 mb-1">更新时间</p>
                                    <p class="font-medium text-gray-900">
                                        {{ platformDetail.updatedAt }}
                                    </p>
                                </div>
                                <div>
                                    <p class="text-sm text-gray-500 mb-1">关联爬虫</p>
                                    <p class="font-medium text-gray-900">
                                        {{ platformDetail.spiderName || '无' }}
                                    </p>
                                </div>
                            </div>
                        </div>

                        <!-- 标签 -->
                        <div class="bg-white rounded-xl shadow-sm border border-gray-200 p-6">
                            <h3 class="text-lg font-bold text-gray-900 mb-4">
                                平台<span class="text-blue-500">标签</span>
                            </h3>
                            <div class="flex flex-wrap gap-2">
                                <el-tag v-for="tag in platformDetail.tags" :key="tag" type="primary" size="default">
                                    {{ tag }}
                                </el-tag>
                            </div>
                        </div>

                        <!-- 平台板块 -->
                        <div v-if="platformDetail.sections && platformDetail.sections.length > 0" class="bg-white rounded-xl shadow-sm border border-gray-200 p-6">
                            <h3 class="text-lg font-bold text-gray-900 mb-4">
                                平台<span class="text-blue-500">板块</span>
                            </h3>
                            <div class="flex flex-wrap gap-2">
                                <el-tag v-for="section in platformDetail.sections" :key="section" type="primary" size="default">
                                    {{ section }}
                                </el-tag>
                            </div>
                        </div>
                    </div>
                </div>
            </div>
        </section>

        <!-- 平台快照时间线 -->
        <section v-if="platformDetail.uuid && !detailLoading && !isMessage" class="py-12 bg-white border-b border-gray-100">
            <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
                <h2 class="text-2xl font-bold text-gray-900 mb-10 flex items-center">
                    <Icon icon="mdi:history" class="text-blue-600 mr-2 text-2xl" />
                    平台<span class="text-blue-500">快照</span>时间线
                </h2>
                <div class="relative py-4">
                    <!-- 时间轴线 -->
                    <div class="absolute top-14 left-0 w-full h-0.5 bg-blue-100"></div>
                    <!-- 滚动容器 -->
                    <div class="flex overflow-x-auto space-x-8 pb-8 px-4 scrollbar-thin scrollbar-thumb-blue-100 scrollbar-track-transparent">
                        <div v-for="(snap, index) in snapshots" :key="index" class="flex-none flex flex-col items-center group relative min-w-40 w-40">
                            <!-- 时间点 -->
                            <div class="mb-2 bg-white px-3 py-1 rounded-full border border-blue-200 text-blue-600 font-medium text-xs shadow-sm z-10 group-hover:border-blue-400 group-hover:bg-blue-50 transition-colors">
                                {{ snap.date }}
                            </div>
                            <!-- 节点圆点 -->
                            <div class="w-3 h-3 rounded-full border-2 border-white bg-blue-300 z-10 shadow-sm mb-4 group-hover:bg-blue-600 group-hover:scale-125 transition-all duration-300"></div>
                            <!-- 图片卡片 -->
                            <div class="w-full bg-white p-1.5 rounded-lg border border-gray-200 shadow-sm hover:shadow-lg hover:-translate-y-1 transition-all duration-300 group-hover:border-blue-200">
                                <div class="relative aspect-video rounded-md overflow-hidden bg-gray-100">
                                    <el-image
                                        :src="snap.image"
                                        :preview-src-list="snapshotPreviewList"
                                        :initial-index="index"
                                        fit="cover"
                                        class="w-full h-full"
                                        loading="lazy"
                                        preview-teleported
                                        hide-on-click-modal
                                    >
                                        <template #placeholder>
                                            <div class="w-full h-full flex items-center justify-center text-gray-400">
                                                <Icon icon="mdi:image-outline" class="text-lg" />
                                            </div>
                                        </template>
                                    </el-image>
                                </div>
                            </div>
                        </div>
                    </div>
                </div>
            </div>
        </section>

        <!-- 平台资源管理 -->
        <section v-if="platformDetail.uuid && !detailLoading && !isMessage" class="py-12 bg-gray-50">
            <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
                <div class="flex justify-between items-center mb-8">
                    <h2 class="text-2xl font-bold text-gray-900 flex items-center space-x-2">
                        <Icon icon="mdi:server-network" class="text-blue-600 text-2xl" />
                        <span>平台<span class="text-blue-500">资源</span>管理</span>
                    </h2>
                    <el-button type="primary" link>
                        <template #icon>
                            <Icon icon="mdi:settings" />
                        </template>
                        资源配置
                    </el-button>
                </div>

                <div class="grid grid-cols-1 md:grid-cols-3 gap-6">
                    <div
                        class="bg-linear-to-br from-blue-50 to-white rounded-2xl p-6 border border-blue-100 shadow-sm cursor-pointer">
                        <div class="flex items-center justify-between mb-4">
                            <div class="flex items-center space-x-3">
                                <div
                                    class="w-12 h-12 bg-linear-to-br from-blue-500 to-cyan-400 rounded-xl flex items-center justify-center">
                                    <Icon icon="mdi:server" class="text-white text-2xl" />
                                </div>
                                <div>
                                    <h3 class="font-bold text-gray-900">代理网络</h3>
                                    <p class="text-sm text-gray-500">全球接入节点</p>
                                </div>
                            </div>
                            <span class="text-green-600 font-bold">87%</span>
                        </div>
                        <div class="space-y-3">
                            <div>
                                <div class="flex justify-between text-sm mb-1">
                                    <span class="text-gray-600">可用节点</span>
                                    <span class="font-medium">152/175</span>
                                </div>
                                <div class="h-2 bg-gray-200 rounded-full overflow-hidden">
                                    <div class="h-full bg-green-500 rounded-full" style="width: 87%"></div>
                                </div>
                            </div>
                            <div class="grid grid-cols-2 gap-3 pt-3">
                                <div class="text-center p-3 bg-white rounded-lg">
                                    <p class="text-sm text-gray-500">响应延迟</p>
                                    <p class="text-lg font-bold text-gray-900">≤2.1s</p>
                                </div>
                                <div class="text-center p-3 bg-white rounded-lg">
                                    <p class="text-sm text-gray-500">可用地区</p>
                                    <p class="text-lg font-bold text-gray-900">24</p>
                                </div>
                            </div>
                        </div>
                    </div>

                    <div
                        class="bg-linear-to-br from-amber-50 to-white rounded-2xl p-6 border border-amber-100 shadow-sm cursor-pointer">
                        <div class="flex items-center justify-between mb-4">
                            <div class="flex items-center space-x-3">
                                <div
                                    class="w-12 h-12 bg-linear-to-br from-amber-500 to-orange-400 rounded-xl flex items-center justify-center">
                                    <Icon icon="mdi:account-key" class="text-white text-2xl" />
                                </div>
                                <div>
                                    <h3 class="font-bold text-gray-900">采集账号</h3>
                                    <p class="text-sm text-gray-500">平台身份资源</p>
                                </div>
                            </div>
                            <span class="text-amber-600 font-bold">64%</span>
                        </div>
                        <div class="space-y-3">
                            <div>
                                <div class="flex justify-between text-sm mb-1">
                                    <span class="text-gray-600">可用账号</span>
                                    <span class="font-medium">89/139</span>
                                </div>
                                <div class="h-2 bg-gray-200 rounded-full overflow-hidden">
                                    <div class="h-full bg-amber-500 rounded-full" style="width: 64%"></div>
                                </div>
                            </div>
                            <div class="grid grid-cols-3 gap-2 pt-3">
                                <div class="text-center p-2 bg-white rounded-lg">
                                    <p class="text-xs text-gray-500">社交</p>
                                    <p class="text-sm font-bold text-gray-900">42</p>
                                </div>
                                <div class="text-center p-2 bg-white rounded-lg">
                                    <p class="text-xs text-gray-500">论坛</p>
                                    <p class="text-sm font-bold text-gray-900">31</p>
                                </div>
                                <div class="text-center p-2 bg-white rounded-lg">
                                    <p class="text-xs text-gray-500">新闻</p>
                                    <p class="text-sm font-bold text-gray-900">16</p>
                                </div>
                            </div>
                        </div>
                    </div>

                    <div
                        class="bg-linear-to-br from-purple-50 to-white rounded-2xl p-6 border border-purple-100 shadow-sm cursor-pointer">
                        <div class="flex items-center justify-between mb-4">
                            <div class="flex items-center space-x-3">
                                <div
                                    class="w-12 h-12 bg-linear-to-br from-purple-500 to-pink-400 rounded-xl flex items-center justify-center">
                                    <Icon icon="mdi:cube-outline" class="text-white text-2xl" />
                                </div>
                                <div>
                                    <h3 class="font-bold text-gray-900">沙盒容器</h3>
                                    <p class="text-sm text-gray-500">隔离执行环境</p>
                                </div>
                            </div>
                            <span class="text-purple-600 font-bold">92%</span>
                        </div>
                        <div class="space-y-3">
                            <div>
                                <div class="flex justify-between text-sm mb-1">
                                    <span class="text-gray-600">可用容器</span>
                                    <span class="font-medium">46/50</span>
                                </div>
                                <div class="h-2 bg-gray-200 rounded-full overflow-hidden">
                                    <div class="h-full bg-purple-500 rounded-full" style="width: 92%"></div>
                                </div>
                            </div>
                            <div class="grid grid-cols-2 gap-3 pt-3">
                                <div class="text-center p-3 bg-white rounded-lg">
                                    <p class="text-sm text-gray-500">CPU负载</p>
                                    <p class="text-lg font-bold text-gray-900">34%</p>
                                </div>
                                <div class="text-center p-3 bg-white rounded-lg">
                                    <p class="text-sm text-gray-500">内存使用</p>
                                    <p class="text-lg font-bold text-gray-900">61%</p>
                                </div>
                            </div>
                        </div>
                    </div>
                </div>
            </div>
        </section>

        <!-- 关联情报 -->
        <section v-if="!isMessage || canSearchMessages" class="py-12 bg-white">
            <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
                <div class="mb-8 flex flex-col sm:flex-row sm:items-center justify-between">
                    <div>
                        <h2 class="text-2xl font-bold text-gray-900 mb-2">关联<span class="text-blue-500">情报</span></h2>
                        <p class="text-gray-600">共 <span class="font-bold text-blue-600">{{ intelligenceTotalResults }}</span> 条相关情报</p>
                    </div>
                    <div class="flex items-center space-x-4 mt-4 sm:mt-0">
                        <div class="flex items-center">
                            <span class="text-gray-700 mr-2">排序:</span>
                            <el-select v-model="intelligenceSortBy" placeholder="选择排序" size="default" style="width: 140px">
                                <el-option label="相关度" value="relevance" />
                                <el-option label="时间最新" value="time" />
                                <el-option v-if="!isMessage" label="优先级最高" value="priority" />
                            </el-select>
                        </div>
                    </div>
                </div>

                <div v-if="intelligenceError" class="text-center py-12 text-gray-500" role="alert">
                    <p>{{ intelligenceError }}</p>
                    <el-button @click="loadRelatedIntelligence">重新加载</el-button>
                </div>
                <div v-else class="space-y-6" v-loading="intelligenceLoading">
                    <div v-for="result in relatedIntelligence" :key="result.uuid"
                        class="bg-white rounded-xl shadow-sm border border-gray-200 p-6 hover:shadow-md transition-shadow">
                        <div class="flex justify-between items-start mb-4">
                            <div class="flex flex-wrap items-center gap-2">
                                <el-tag size="small" effect="plain">{{ entityTypeLabels[result.record_type || result.entity_type] || result.entity_type }}</el-tag>
                                <el-tag v-if="result.section" size="small">{{ {channel:'频道',group:'群组',supergroup:'超级群'}[result.section] || result.section }}</el-tag>
                                <el-tag v-if="result.entity_type!=='message'" :type="getConfidenceInfo(result.confidence).type" size="small">{{ getConfidenceInfo(result.confidence).text }}</el-tag>
                                <el-tag v-if="result.nsfw" type="danger" size="small">NSFW</el-tag>
                            </div>
                            <span class="text-sm text-gray-500 shrink-0">{{ formatDateTime(result.update_at) }}</span>
                        </div>
                        <h3 class="text-lg font-bold text-gray-900 mb-3 search-highlight" v-html="sanitizeHtml(result.title)"></h3>
                        <p class="text-gray-600 mb-4 search-highlight" v-html="sanitizeHtml(truncateContent(result.clean_content, 200)) || '暂无分析内容'"></p>
                        <div class="flex flex-wrap gap-2 mb-4">
                            <el-tag v-for="tag in result.keywords" :key="tag" size="small" type="info" effect="plain">
                                {{ tag }}
                            </el-tag>
                        </div>
                        <div class="flex justify-between items-center text-sm text-gray-500">
                            <span>来源: 
                                <router-link v-if="result.platform_id" :to="`/details/platform/${result.platform_id}`"
                                    class="text-blue-600 hover:text-blue-800 items-center underline">
                                    <span class="font-medium">{{ result.platform }}</span>
                                </router-link>
                                <span v-else class="font-medium">{{ result.platform }}</span>
                            </span>
                            <span>作者: 
                                <router-link v-if="result.author_uuid" :to="`/user/${result.author_uuid}`"
                                    class="text-blue-600 hover:text-blue-800 items-center underline">
                                    <span class="font-medium">{{ result.author_name }}</span>
                                </router-link>
                                <span v-else class="font-medium">{{ result.author_name }}</span>
                            </span>
                            <div class="flex items-center space-x-4">
                                <el-button
                                    type="primary" 
                                    link
                                    v-if="!isMessage || hasPerm(PERM.operations.target.highlight.update)"
                                    @click="toggleHighlight(result)"
                                    :loading="result._highlightLoading"
                                >
                                    <template #icon>
                                        <Icon :icon="result.is_highlighted ? 'mdi:star' : 'mdi:star-outline'" />
                                    </template>
                                    {{ result.is_highlighted ? '取消重点目标' : '设置重点目标' }}
                                </el-button>
                                <router-link v-if="getDetailRoute(result.entity_type, result.uuid, result)" :to="getDetailRoute(result.entity_type, result.uuid, result)" class="text-blue-600 hover:text-blue-800 flex items-center">
                                    查看详情
                                    <Icon icon="mdi:arrow-right" class="ml-1" />
                                </router-link>
                            </div>
                        </div>
                    </div>

                    <div v-if="relatedIntelligence.length === 0 && !intelligenceLoading" class="text-center py-12 text-gray-500">
                        暂无相关情报数据
                    </div>

                    <div class="flex justify-center mt-8" v-if="intelligenceTotalResults > 0">
                        <el-pagination
                            v-model:current-page="intelligenceCurrentPage"
                            :page-size="intelligencePageSize"
                            :total="intelligenceTotalResults"
                            layout="prev, pager, next"
                            background
                        />
                    </div>
                </div>
            </div>
        </section>
        </template>
    </div>
</template>

<script setup>
import RelatedFiles from '@/components/files/RelatedFiles.vue'
import { useManagedFiles } from '@/composables/useManagedFiles'

import { ref, computed, watch, onMounted, onBeforeUnmount, nextTick, markRaw } from "vue";
import { useRoute } from "vue-router";
import { Icon } from "@iconify/vue";
import { ElMessage, ElNotification } from "element-plus";
import * as echarts from "echarts";
import Header from "@/components/Header.vue";
import DetailPageHeader from "@/components/page-header/DetailPageHeader.vue";
import { getCosUrl } from "@/utils/cos";
import { platformApi } from "@/api/platform";
import { searchApi } from "@/api/search";
import { highlightApi } from "@/api/highlight";
import { formatDate, formatDateTime } from "@/utils/action";
import MobilePlatformDetail from '@/components/platform/MobilePlatformDetail.vue';
import CredentialManager from '@/components/platform/CredentialManager.vue';
import { useMobileViewport } from '@/composables/useMobileViewport';
import { PERM } from '@/utils/permissions';
import { hasPerm } from '@/utils/permissionKit';
import { sanitizeHtml } from '@/utils/markdown';
import { entityDetailPath } from '@/components/target/targetContent'
import { safeMode } from '@/stores/safeMode'
import { messageApi } from '@/api/message'

defineOptions({ name: "PlatformDetail" });

const props = defineProps({
    id: { type: String, required: false }
});

const route = useRoute();
const { isMobile } = useMobileViewport();
const detailLoading = ref(false);
const detailError = ref('');
const intelligenceError = ref('');
const trendError = ref('');
const mobileTrendBuckets = ref([]);
let detailGeneration = 0;
let intelligenceGeneration = 0;
let pageAlive = true;
const platformId = computed(() => props.id || route.params.id);

const RANGE_CONFIG = {
    trend30d: { n: 30, unit: "day" },
    trend90d: { n: 90, unit: "day" },
    trend1y: { n: 12, unit: "month" }
};

const currentRange = ref("trend30d");
const trendChart = ref(null);
const platformTrendLoading = ref(false);
let trendFetchGeneration = 0;
const trendChangeDisplay = ref("—");
const trendDailyDisplay = ref("—");
const trendChangeRateRaw = ref(null);
const platformDetail = ref({
    uuid: "", name: "", description: "", type: "", status: "", netType: "", createdAt: "", updatedAt: "", spiderName: "", url: "", logo: "", tags: [], sections: [], category: "", subCategory: ""
});
const { items: platformFiles, mapping: logoMap } = useManagedFiles('platform', platformDetail)
const platformView = computed(() => {
    const value = platformDetail.value
    return { ...value, logo: logoMap.value.bind(value.uuid, 'logo', 'logo', value.logo) }
})
const isMessage = computed(() => platformDetail.value.type === 'message')
const canSearchMessages = computed(() => hasPerm(PERM.operations.search.entity.execute) && hasPerm(PERM.operations.content.message.read))
const chatCards = computed(() => {
    const stats = platformDetail.value.messageStats || {}
    return [
        { label:'可见消息', value:stats.messages, icon:'mdi:message-text-outline' },
        { label:'群组', value:stats.groups, icon:'mdi:account-group-outline' },
        { label:'频道', value:stats.channels, icon:'mdi:bullhorn-outline' },
        { label:'今日新增消息', value:stats.today, icon:'mdi:calendar-today' },
    ]
})
let chatSnapshot = ''
const statistics = ref({ totalData: 125430, related_actions: 3420, lastUpdate: "2小时前", todayNew: 1250 });
const categoryStats = ref([
    { name: "视频内容", count: 45230, percentage: 36, color: "bg-blue-500" },
    { name: "用户评论", count: 38240, percentage: 30, color: "bg-green-500" },
    { name: "弹幕数据", count: 25120, percentage: 20, color: "bg-purple-500" },
    { name: "其他数据", count: 16840, percentage: 14, color: "bg-amber-500" }
]);
const snapshots = ref([
    { date: "2024-01-01", image: "https://www.horosama.com/api/image_all/anime/1080p/pc/1D7777CC99E23305868038B5DD305e02.jpg" },
    { date: "2024-03-15", image: "https://www.horosama.com/api/image_all/anime/1080p/pc/1D7777CC99E23305868038B5DD305e02.jpg" },
    { date: "2024-06-20", image: "https://www.horosama.com/api/image_all/anime/1080p/pc/1D7777CC99E23305868038B5DD305e02.jpg" },
    { date: "2024-09-10", image: "https://www.horosama.com/api/image_all/anime/1080p/pc/1D7777CC99E23305868038B5DD305e02.jpg" },
    { date: "2024-12-25", image: "https://www.horosama.com/api/image_all/anime/1080p/pc/1D7777CC99E23305868038B5DD305e02.jpg" },
    { date: "2025-01-01", image: "https://www.horosama.com/api/image_all/anime/1080p/pc/1D7777CC99E23305868038B5DD305e02.jpg" }
]);
const relatedIntelligence = ref([]);
const entityTypeLabels = { article: '文章', forum: '论坛', post: '贴文', message:'消息', conversation:'群组与频道' };
const intelligenceSortBy = ref("relevance");
const intelligenceCurrentPage = ref(1);
const intelligencePageSize = ref(5);
const intelligenceTotalResults = ref(0);
const intelligenceLoading = ref(false);

const snapshotPreviewList = computed(() => snapshots.value.map((s) => s.image));

const trendChangeRateClass = computed(() => {
    const v = trendChangeRateRaw.value;
    if (v == null) return "text-gray-500";
    if (v > 0) return "text-green-600";
    if (v < 0) return "text-red-600";
    return "text-gray-900";
});

watch([platformId, safeMode, canSearchMessages], () => {
    if (chatSnapshot) messageApi.closeSnapshot(chatSnapshot)
    chatSnapshot = ''
    intelligenceGeneration++;
    relatedIntelligence.value = [];
    intelligenceTotalResults.value = 0;
    intelligenceCurrentPage.value = 1;
    mobileTrendBuckets.value = [];
    loadPlatformDetail();
    fetchPlatformNewDataStatus();
});
watch(isMobile, mobile => {
    // 断点切换会替换图表 DOM，旧实例应先释放。
    if (trendChart.value) { trendChart.value.dispose(); trendChart.value = null; }
    if (handleResize) { window.removeEventListener('resize', handleResize); handleResize = null; }
    if (mobile) fetchPlatformNewDataStatus(); else initChart();
});
watch(intelligenceCurrentPage, () => loadRelatedIntelligence());
watch(intelligenceSortBy, () => {
    if (chatSnapshot) messageApi.closeSnapshot(chatSnapshot)
    chatSnapshot = ''
    if (intelligenceCurrentPage.value === 1) loadRelatedIntelligence();
    else intelligenceCurrentPage.value = 1;
});

let handleResize = null;
async function loadPlatformDetail() {
        if (isMobile.value && !hasPerm(PERM.operations.content.platform.read)) return;
        const id = platformId.value;
        const generation = ++detailGeneration;
        detailLoading.value = true;
        detailError.value = '';
        try {
            const response = await platformApi.getPlatformDetail(id);
            if (!pageAlive || generation !== detailGeneration || id !== platformId.value) return;
            if (response.code === 0 && response.data) {
                const data = response.data;
                platformDetail.value = {
                    uuid: data.id || "", name: data.name || "", description: data.description || "", type: data.type || "", status: data.status || "", netType: data.net_type || "", createdAt: formatDate(data.created_at), updatedAt: formatDate(data.updated_at), url: data.url || "", logo: data.logo || "", tags: data.tags || [], sections: data.sections || [], category: data.category || "", subCategory: data.sub_category || "", spiderName: data.spider_name || "", confidence: data.confidence,
                    messageStats: data.message_stats
                };
                detailLoading.value = false;
                loadRelatedIntelligence();
            } else throw new Error(response.message || '平台资料不存在');
        } catch (error) {
            if (!pageAlive || generation !== detailGeneration || id !== platformId.value) return;
            if (error.code === 240451) {
                detailError.value = error.message;
                return;
            }
            detailError.value = '平台资料加载失败，请重试';
            console.error("加载平台详情失败:", error);
            ElNotification({ title: "加载失败", message: "获取平台详情失败，请稍后重试", type: "error", position: "top-right", duration: 3000 });
        } finally {
            if (generation === detailGeneration) detailLoading.value = false;
        }
    }
    function getStatusType(status) {
        const statusMap = { 正常: "success", 异常: "danger", 维护中: "warning", 已停用: "info" };
        return statusMap[status] || "info";
    }
    function formatBucketLabel(periodStart, unit) {
        const d = new Date(periodStart);
        if (Number.isNaN(d.getTime())) return String(periodStart);
        if (unit === "month") {
            return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
        }
        if (unit === "week") {
            return `${d.getMonth() + 1}/${d.getDate()}`;
        }
        return `${d.getMonth() + 1}/${d.getDate()}`;
    }

    function formatChangeRatePercent(value) {
        if (value == null || Number.isNaN(Number(value))) return "—";
        const n = Number(value);
        const sign = n > 0 ? "+" : "";
        return `${sign}${n.toFixed(2)}%`;
    }

    function applyTrendChartOption(labels, values, unit) {
        if (!trendChart.value) return;
        const hasData = labels.length > 0;
        const showEndpointTrendLine = labels.length > 1 && values.length > 1;
        const manyDayLabels = unit === "day" && labels.length > 20;
        const endpointSeriesData = showEndpointTrendLine
            ? labels.map((_, i) => {
                if (i === 0) return values[0];
                if (i === labels.length - 1) return values[values.length - 1];
                return null;
            })
            : [];
        const TREND_SERIES_NAME = "新增数量";
        const option = {
            grid: {
                left: 12,
                right: 10,
                top: 24,
                bottom: manyDayLabels ? 40 : 26,
                containLabel: true
            },
            xAxis: {
                type: "category",
                data: hasData ? labels : [],
                axisLine: { lineStyle: { color: "#e5e7eb" } },
                axisLabel: {
                    color: "#6b7280",
                    fontSize: 11,
                    margin: 6,
                    rotate: manyDayLabels ? 45 : 0
                }
            },
            yAxis: {
                type: "value",
                axisLine: { lineStyle: { color: "#e5e7eb" } },
                axisLabel: {
                    color: "#6b7280",
                    fontSize: 12,
                    formatter: (val) => {
                        if (val >= 1000) return `${(val / 1000).toFixed(val >= 10000 ? 0 : 1)}k`;
                        return String(val);
                    }
                },
                splitLine: { lineStyle: { color: "#f3f4f6", type: "dashed" } }
            },
            series: [
                {
                    name: TREND_SERIES_NAME,
                    data: hasData ? values : [],
                    type: "line",
                    smooth: true,
                    symbol: "circle",
                    symbolSize: 6,
                    showSymbol: true,
                    emphasis: { focus: "series", scale: true },
                    lineStyle: { width: 3, color: "#3b82f6" },
                    itemStyle: { color: "#3b82f6", borderColor: "#ffffff", borderWidth: 2 },
                    areaStyle: {
                        color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
                            { offset: 0, color: "rgba(59, 130, 246, 0.3)" },
                            { offset: 1, color: "rgba(59, 130, 246, 0.05)" }
                        ])
                    },
                    z: 3
                },
                ...(showEndpointTrendLine
                    ? [
                        {
                            name: "首尾趋势线",
                            type: "line",
                            data: endpointSeriesData,
                            connectNulls: true,
                            symbol: "none",
                            silent: true,
                            tooltip: { show: false },
                            emphasis: { disabled: true },
                            lineStyle: {
                                color: "#f59e0b",
                                width: 2,
                                type: "dashed",
                                opacity: 0.9
                            },
                            z: 2
                        }
                    ]
                    : [])
            ],
            tooltip: {
                trigger: "axis",
                triggerOn: "mousemove",
                confine: true,
                axisPointer: {
                    type: "cross",
                    snap: true,
                    label: {
                        show: true,
                        precision: 0,
                        backgroundColor: "rgba(59, 130, 246, 0.9)",
                        color: "#fff"
                    },
                    crossStyle: { color: "#93c5fd", width: 1, type: "dashed" }
                },
                backgroundColor: "rgba(255, 255, 255, 0.95)",
                borderColor: "#e5e7eb",
                borderWidth: 1,
                textStyle: { color: "#1f2937" },
                formatter: (params) => {
                    const list = Array.isArray(params) ? params : [params];
                    const p =
                        list.find((it) => it && it.seriesName === TREND_SERIES_NAME && it.value != null) ??
                        list.find((it) => it && it.value != null) ??
                        list[0];
                    if (!p) return "";
                    const v = p.value;
                    const num = Number(v);
                    const label = p.axisValueLabel ?? p.name ?? "";
                    return `${label}<br/>数量（纵坐标）: <b>${Number.isFinite(num) ? num.toLocaleString() : v}</b> 条`;
                }
            }
        };
        if (!hasData) {
            option.graphic = [
                {
                    type: "text",
                    left: "center",
                    top: "middle",
                    style: { text: "暂无趋势数据", fill: "#9ca3af", fontSize: 14 }
                }
            ];
        } else {
            option.graphic = [];
        }
        trendChart.value.setOption(option, true);
        requestAnimationFrame(() => trendChart.value?.resize());
    }

    async function fetchPlatformNewDataStatus() {
        if (isMobile.value && !hasPerm(PERM.operations.content.platform.read)) return;
        const id = platformId.value;
        const rangeKey = currentRange.value;
        const cfg = RANGE_CONFIG[rangeKey];
        if (!id || !cfg) return;
        const myGen = ++trendFetchGeneration;
        platformTrendLoading.value = true;
        trendError.value = '';
        try {
            const res = await platformApi.getPlatformNewDataStatus(id, { n: cfg.n, unit: cfg.unit });
            if (myGen !== trendFetchGeneration) return;
            if (currentRange.value !== rangeKey || platformId.value !== id) return;
            const data = res?.data;
            if (!data) {
                mobileTrendBuckets.value = [];
                trendChangeDisplay.value = "—";
                trendDailyDisplay.value = "—";
                trendChangeRateRaw.value = null;
                applyTrendChartOption([], [], cfg.unit);
                return;
            }
            const buckets = Array.isArray(data.buckets) ? data.buckets : [];
            const labels = buckets.map((b) => formatBucketLabel(b.period_start, data.unit || cfg.unit));
            const values = buckets.map((b) => Number(b.doc_count) || 0);
            mobileTrendBuckets.value = labels.map((label, index) => ({ label, value: values[index] }));
            trendChangeRateRaw.value =
                data.change_rate_percent == null ? null : Number(data.change_rate_percent);
            trendChangeDisplay.value = formatChangeRatePercent(data.change_rate_percent);
            const avg = data.average_daily;
            trendDailyDisplay.value =
                avg == null ? "—" : `${Number(avg).toLocaleString()}条`;
            applyTrendChartOption(labels, values, data.unit || cfg.unit);
        } catch {
            if (myGen !== trendFetchGeneration) return;
            if (currentRange.value !== rangeKey || platformId.value !== id) return;
            trendChangeDisplay.value = "—";
            trendDailyDisplay.value = "—";
            trendChangeRateRaw.value = null;
            mobileTrendBuckets.value = [];
            trendError.value = '新增趋势加载失败，请重试';
            applyTrendChartOption([], [], cfg.unit);
        } finally {
            if (myGen === trendFetchGeneration) platformTrendLoading.value = false;
        }
    }

    function onTrendRangeChange() {
        fetchPlatformNewDataStatus();
    }

    function initChart() {
        nextTick(() => {
            const chartDom = document.getElementById("platform-detail-trend-chart");
            if (!chartDom) return;
            trendChart.value = markRaw(echarts.init(chartDom));
            applyTrendChartOption([], [], "day");
            fetchPlatformNewDataStatus();
            handleResize = () => trendChart.value?.resize();
            window.addEventListener("resize", handleResize);
        });
    }
    function refreshData() {
        ElNotification({ title: "刷新数据", message: "正在刷新平台数据，请稍候...", type: "info", position: "top-right", duration: 3000 });
    }
    function exportData() {
        ElNotification({ title: "导出数据", message: "正在准备导出数据，请稍候...", type: "info", position: "top-right", duration: 3000 });
    }
    function configurePlatform() {
        ElNotification({ title: "配置平台", message: "正在打开平台配置页面...", type: "info", position: "top-right", duration: 3000 });
    }
    async function loadRelatedIntelligence() {
        if (!platformDetail.value.name || detailLoading.value || (isMobile.value && !hasPerm(PERM.operations.search.entity.execute))) return;
        const id = platformId.value;
        const name = platformDetail.value.name;
        const generation = ++intelligenceGeneration;
        intelligenceError.value = '';
        try {
            intelligenceLoading.value = true;
            const params = { page: intelligenceCurrentPage.value, page_size: intelligencePageSize.value, sort_by: intelligenceSortBy.value, platform: platformDetail.value.name };
            if (isMessage.value) {
                if (!canSearchMessages.value) {
                    relatedIntelligence.value = []
                    intelligenceTotalResults.value = 0
                    return
                }
                Object.assign(params, { entity_type:['message'], message_records:['conversation','message'], snapshot:chatSnapshot || 'start' })
            }
            const response = await searchApi.searchEntity(params);
            if (!pageAlive || generation !== intelligenceGeneration || id !== platformId.value || name !== platformDetail.value.name) {
                if (params.snapshot === 'start') messageApi.closeSnapshot(response.data?.snapshot)
                return
            }
            if (isMessage.value) chatSnapshot = response.data?.snapshot || ''
            if (response.code === 0 && response.data) {
                relatedIntelligence.value = response.data.items || [];
                intelligenceTotalResults.value = response.data.total || 0;
            } else throw new Error(response.message || '关联情报加载失败');
        } catch (error) {
            if (generation === intelligenceGeneration && chatSnapshot && error.response?.data?.data?.reason === 'snapshot_expired') {
                messageApi.closeSnapshot(chatSnapshot)
                chatSnapshot = ''
                return loadRelatedIntelligence()
            }
            if (!pageAlive || generation !== intelligenceGeneration || id !== platformId.value) return;
            intelligenceError.value = '关联情报加载失败，请重试';
            console.error("加载关联情报失败:", error);
            ElMessage.error("加载关联情报失败，请稍后重试");
            relatedIntelligence.value = [];
            intelligenceTotalResults.value = 0;
        } finally {
            if (generation === intelligenceGeneration) intelligenceLoading.value = false;
        }
    }
    function truncateContent(content, maxLength) {
        if (!content) return "";
        const tempDiv = document.createElement("div");
        tempDiv.innerHTML = content;
        const textContent = tempDiv.textContent || tempDiv.innerText || "";
        if (textContent.length <= maxLength) return content;
        let truncated = "";
        let currentLength = 0;
        const walk = (node) => {
            if (currentLength >= maxLength) return;
            if (node.nodeType === Node.TEXT_NODE) {
                const remaining = maxLength - currentLength;
                if (node.textContent.length <= remaining) { truncated += node.textContent; currentLength += node.textContent.length; }
                else { truncated += node.textContent.substring(0, remaining) + "..."; currentLength = maxLength; }
            } else if (node.nodeType === Node.ELEMENT_NODE) {
                truncated += `<${node.tagName.toLowerCase()}>`;
                for (const child of node.childNodes) walk(child);
                truncated += `</${node.tagName.toLowerCase()}>`;
            }
        };
        for (const child of tempDiv.childNodes) walk(child);
        return truncated;
    }
    function getConfidenceInfo(confidence) {
        if (confidence === 0) return { text: "零信任", type: "danger" };
        if (confidence > 0 && confidence <= 0.4) return { text: "低", type: "info" };
        if (confidence > 0.4 && confidence <= 0.7) return { text: "中", type: "" };
        return { text: "高", type: "warning" };
    }
    function getDetailRoute(entityType, uuid, result) {
        if (entityType === 'message' && result) return entityDetailPath(result)
        if (!uuid || !['article', 'forum', 'post'].includes(entityType) || !hasPerm(PERM.operations.content[entityType].read)) return '';
        return `/details/${entityType}/${uuid}`;
    }
    async function toggleHighlight(result) {
        if (!result || !result.uuid || result._highlightLoading || (isMobile.value && !hasPerm(PERM.operations.target.highlight.update))) return;
        result._highlightLoading = true;
        try {
            const isHighlighted = result.is_highlighted;
            const entityType = result.entity_type?.toLowerCase() || "article";
            const requestData = isHighlighted ? { is_highlighted: false } : { is_highlighted: true, highlight_reason: "用户在平台详情页标记" };
            const response = await highlightApi.setHighlight(entityType, result.uuid, requestData);
            if (response.code === 0) {
                result.is_highlighted = !isHighlighted;
                ElMessage.success(isHighlighted ? "已取消重点目标" : "已设置为重点目标");
            } else {
                ElMessage.error(response.message || (isHighlighted ? "取消重点目标失败" : "设置重点目标失败"));
            }
        } catch (err) {
            console.error("操作重点目标失败:", err);
            ElMessage.error("操作失败，请稍后重试");
        } finally {
            result._highlightLoading = false;
        }
    }

onMounted(() => {
    loadPlatformDetail();
    if (isMobile.value) fetchPlatformNewDataStatus(); else initChart();
});

onBeforeUnmount(() => {
    pageAlive = false;
    if (chatSnapshot) messageApi.closeSnapshot(chatSnapshot)
    detailGeneration++;
    intelligenceGeneration++;
    trendFetchGeneration++;
    if (trendChart.value) trendChart.value.dispose();
    if (handleResize) window.removeEventListener("resize", handleResize);
});
</script>

<style scoped>
.search-highlight :deep(em) {
    font-style: normal;
    color: #dc2626;
    font-weight: 700;
}
</style>
