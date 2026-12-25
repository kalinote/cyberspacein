<template>
    <div class="min-h-screen bg-gray-50 flex flex-col" :class="{ 'mobile-reading-page': isMobile }">
        <Header />

        <div v-if="loading" class="flex items-center justify-center h-96">
            <div class="text-center">
                <Icon icon="mdi:loading" class="text-4xl text-blue-500 animate-spin mb-2" />
                <p class="text-gray-600">加载中...</p>
            </div>
        </div>

        <div v-else-if="error" class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-12">
            <div class="bg-white rounded-xl shadow-sm border border-red-200 p-8 text-center">
                <Icon icon="mdi:alert-circle" class="block mx-auto text-red-500 text-5xl mb-4" />
                <h2 class="text-xl font-bold text-gray-900 mb-2">加载失败</h2>
                <p class="text-gray-600 mb-4">{{ error }}</p>
                <el-button type="primary" @click="$router.back()">返回</el-button>
            </div>
        </div>

        <div v-else-if="forumData" class="flex flex-col forum-detail-page">
            <MobileDetailHeader
                v-if="isMobile"
                :entity="forumData"
                :info-items="forumInfoItems"
                :status-labels="[getThreadTypeText(forumData.thread_type), ...(forumData.status_flags || []).map(getStatusFlagText)]"
            />
            <div v-else>
            <DetailPageHeader
                :title="forumData.title || '无标题'"
                :subtitle="forumData.uuid"
            >
                <template #tags>
                    <el-tag v-if="forumData.spider_name" type="primary" size="default">
                        {{ forumData.spider_name }}
                    </el-tag>
                    <el-tag v-if="forumData.section" type="primary" size="default">
                        {{ forumData.section }}
                    </el-tag>
                    <el-tag v-if="forumData.category_tag" type="warning" size="default">
                        {{ forumData.category_tag }}
                    </el-tag>
                    <el-tag :type="getThreadTypeTag(forumData.thread_type)" size="default">
                        {{ getThreadTypeText(forumData.thread_type) }}
                    </el-tag>
                    <el-tag v-for="flag in forumData.status_flags" :key="flag" type="primary" size="default">
                        {{ getStatusFlagText(flag) }}
                    </el-tag>
                    <el-tag v-if="forumData.nsfw" type="danger" size="default">
                        NSFW
                    </el-tag>
                    <el-tag v-if="forumData.aigc" type="warning" size="default">
                        AIGC
                    </el-tag>
                    <el-tag v-if="forumData.floor" type="primary" size="default" class="shrink-0">
                        {{ forumData.floor }}楼
                    </el-tag>
                </template>
                <template #extra>
                    <AddToEvidenceButton :entity="{ ...forumData, entity_type: 'forum' }" />
                    <el-link v-if="forumData.url" :href="forumData.url" target="_blank" type="primary" class="text-sm">
                        <template #icon>
                            <Icon icon="mdi:open-in-new" />
                        </template>
                        查看原文
                    </el-link>
                    <router-link v-if="forumData.topic_thread_uuid && forumData.thread_type !== 'thread'" :to="`/details/forum/${forumData.topic_thread_uuid}`" class="text-sm text-blue-600 hover:text-blue-800 flex items-center">
                        <Icon icon="mdi:forum" class="mr-1" />
                        查看主贴
                    </router-link>
                </template>
            </DetailPageHeader>

            <section v-if="forumInfoItems.length || hasForumInfoTags" class="py-6 bg-white">
                <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
                    <div class="rounded-xl border border-gray-200 bg-gray-50/60 p-4 sm:p-5 shadow-sm">
                        <dl
                            v-if="forumInfoItems.length"
                            class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6 gap-x-5 gap-y-3.5"
                        >
                            <div
                                v-for="item in forumInfoItems"
                                :key="item.key"
                                class="min-w-0"
                            >
                                <dt class="text-xs text-gray-500 leading-tight">{{ item.label }}</dt>
                                <dd
                                    class="mt-0.5 text-sm font-medium text-gray-900"
                                    :class="{
                                        'font-mono text-xs': item.mono,
                                        'break-all': item.breakAll,
                                    }"
                                >
                                    <router-link
                                        v-if="item.to"
                                        :to="item.to"
                                        class="text-blue-600 hover:text-blue-800 inline-flex items-center gap-0.5 max-w-full"
                                    >
                                        <span class="truncate">{{ item.value }}</span>
                                        <Icon icon="mdi:chevron-right" class="shrink-0 text-base" />
                                    </router-link>
                                    <span
                                        v-else
                                        class="block truncate"
                                        :title="item.value"
                                    >{{ item.value }}</span>
                                </dd>
                            </div>
                        </dl>
                        <div
                            v-if="hasForumInfoTags"
                            :class="forumInfoItems.length ? 'mt-4 pt-4 border-t border-gray-200' : ''"
                        >
                            <p class="text-xs text-gray-500 mb-2">标签</p>
                            <div class="flex flex-wrap gap-1.5">
                                <el-tag
                                    v-for="tag in forumData.tags"
                                    :key="tag"
                                    type="info"
                                    size="small"
                                >
                                    {{ tag }}
                                </el-tag>
                            </div>
                        </div>
                    </div>
                </div>
            </section>
            </div>

            <div class="detail-workbench-wrap shrink-0 lg:min-h-[calc(100dvh-4rem)]">
            <section
                class="shrink-0 py-6 bg-gray-50 flex flex-col overflow-hidden lg:h-[calc(100dvh-4rem)] lg:max-h-[calc(100dvh-4rem)] lg:min-h-120"
            >
                <div class="w-full h-full min-h-0 px-4 sm:px-6 lg:px-8 flex flex-col">
                    <ArticleDetailWorkbench
                        v-model:mobile-panel="mobilePanel"
                        class="flex-1 min-h-0"
                        :constrain-height="workbenchHeightEnabled"
                        :pane-storage-key="FORUM_DETAIL_PANE_STORAGE_KEY"
                        :pane-defaults="FORUM_DETAIL_PANE_DEFAULTS"
                        :sorted-markings="getSortedMarkingsByRegion(currentRegion)"
                        :active-marking-id="activeMarkingId"
                        @marking-update="handleUpdateMarking"
                        @marking-delete="handleDeleteMarking"
                        @marking-hover="handleMarkingHover"
                        @pane-resized="handlePaneResized"
                    >
                        <template #center-top>
                            <div v-if="!isMobile" class="absolute inset-0 pointer-events-none z-10" aria-hidden="true">
                                <MarkingConnector
                                    :markings="getMarkingsByRegion(currentRegion)"
                                    :active-marking-id="activeMarkingId"
                                />
                                <KeywordConnector
                                    :selected-keywords="selectedKeywords"
                                    :keyword-tag-refs="keywordTagRefs"
                                    :keyword-colors="keywordColors"
                                    :active-tab="activeTab"
                                />
                                <KeywordConnector
                                    :selected-keywords="selectedEntityKeys"
                                    :keyword-tag-refs="entityTagRefs"
                                    :keyword-colors="entityColors"
                                    data-attribute="data-entity"
                                    highlight-selector=".entity-highlight"
                                    :active-tab="activeTab"
                                />
                            </div>
                            <div
                                class="forum-content-panel flex h-full min-h-0 flex-1 flex-col bg-white rounded-xl shadow-sm border border-gray-200 p-6"
                                :class="{ 'forum-content-panel--fullscreen': isContentFullscreen }"
                            >
                                <MobileReadingFormat v-if="isMobile" v-model="activeTab" :entity="forumData" />
                                <div v-if="!isMobile" class="mb-4 flex shrink-0 items-center justify-between">
                                    <h2 v-if="!isMobile" class="text-2xl font-bold text-gray-900 flex items-center">
                                        <Icon icon="mdi:forum" class="text-blue-600 mr-2" />
                                        帖子<span class="text-blue-500">内容</span>
                                    </h2>
                                    <div class="flex items-center gap-2">
                                        <el-button
                                            v-if="activeTab === 'safe-raw'"
                                            type="default"
                                            size="small"
                                            @click="handleFormat"
                                        >
                                            <template #icon>
                                                <Icon icon="mdi:code-braces" />
                                            </template>
                                            格式化
                                        </el-button>
                                        <el-button
                                            v-if="activeTab === 'safe-raw' && hasPerm(PERM.operations.content.forum.update)"
                                            :loading="savingContent"
                                            type="primary"
                                            size="small"
                                            @click="handleSaveSafeContent"
                                        >
                                            <template #icon>
                                                <Icon icon="mdi:content-save" />
                                            </template>
                                            保存
                                        </el-button>
                                        <el-button
                                            size="small"
                                            v-if="!isMobile"
                                            :aria-label="isContentFullscreen ? '退出全屏' : '全屏查看'"
                                            :aria-pressed="isContentFullscreen"
                                            @click="isContentFullscreen = !isContentFullscreen"
                                        >
                                            <template #icon>
                                                <Icon :icon="isContentFullscreen ? 'mdi:fullscreen-exit' : 'mdi:fullscreen'" />
                                            </template>
                                            {{ isContentFullscreen ? '退出全屏' : '全屏查看' }}
                                        </el-button>
                                    </div>
                                </div>
                                <el-tabs v-model="activeTab" class="forum-tabs min-h-0 flex-1 flex flex-col">
                                    <el-tab-pane v-if="forumData.clean_content" label="纯文本内容" name="clean">
                                        <div
                                            ref="cleanContentRef"
                                            class="prose max-w-none select-text"
                                            @mouseup="handleCleanContentMouseUp"
                                            @touchend="handleCleanContentMouseUp"
                                        >
                                            <pre class="whitespace-pre-wrap wrap-break-word text-gray-700 leading-relaxed" v-html="highlightedCleanContent"></pre>
                                        </div>
                                    </el-tab-pane>
                                    <el-tab-pane v-if="!forumData.clean_content" label="内容" name="empty">
                                        <div class="text-center py-12 text-gray-400 flex flex-col items-center">
                                            <Icon icon="mdi:text-box-remove-outline" class="text-5xl mb-2" />
                                            <p>暂无内容，点击开始分析以分析实体内容</p>
                                        </div>
                                    </el-tab-pane>
                                    <el-tab-pane v-if="forumData.safe_raw_content" label="安全渲染内容" name="rendered">
                                        <div
                                            ref="renderedContentRef"
                                            class="prose max-w-none forum-content marking-content select-text"
                                            v-html="readingPreview"
                                            @mouseup="handleRenderedContentMouseUp"
                                            @touchend="handleRenderedContentMouseUp"
                                        ></div>
                                    </el-tab-pane>
                                    <el-tab-pane v-if="forumData.translate_content" label="翻译内容" name="translate">
                                        <div
                                            ref="translateContentRef"
                                            class="prose max-w-none select-text"
                                            @mouseup="handleTranslateContentMouseUp"
                                            @touchend="handleTranslateContentMouseUp"
                                        >
                                            <pre class="whitespace-pre-wrap wrap-break-word text-gray-700 leading-relaxed" v-html="highlightedTranslateContent"></pre>
                                        </div>
                                    </el-tab-pane>
                                    <el-tab-pane v-if="forumData.raw_content" label="原始源代码" name="raw">
                                        <MonacoEditor
                                            ref="rawEditorRef"
                                            :model-value="forumData.raw_content"
                                            :read-only="true"
                                            language="html"
                                        />
                                    </el-tab-pane>
                                    <el-tab-pane v-if="forumData.safe_raw_content" label="安全内容代码" name="safe-raw">
                                        <MobileSafeEditor v-if="isMobile" :key="uuid" v-model="editableSafeRawContent"
                                            :editable="hasPerm(PERM.operations.content.forum.update)" :version="Boolean(forumData.safe_content_version)"
                                            :saving="savingContent" :preview="readingPreview" @save="handleSaveSafeContent" />
                                        <MonacoEditor v-else
                                            ref="safeRawEditorRef"
                                            v-model="editableSafeRawContent"
                                            :read-only="!hasPerm(PERM.operations.content.forum.update)"
                                            language="html"
                                        />
                                    </el-tab-pane>
                                </el-tabs>
                            </div>
                        </template>

                        <template #center-bottom>
                            <div
                                class="flex h-full min-h-0 flex-col gap-6"
                                :class="hasCenterBottomExtraCards ? 'overflow-y-auto overflow-x-hidden' : 'overflow-hidden'"
                            >
                                <RelatedFiles v-if="isMobile && hasFiles" compact
                                    :items="related" :busy="filesBusy" :failed="filesFailed" :allow-detach="canDetach"
                                    @changed="loadForumDetail" @retry="reloadFiles" />
                                <Timeline
                                    v-if="showForumTimeline"
                                    :fill-height="!hasCenterBottomExtraCards && workbenchHeightEnabled"
                                    :entity-type="forumData.entity_type"
                                    :source-id="forumData.source_id"
                                    :current-uuid="forumData.uuid"
                                    :current-raw-content="forumData.raw_content || ''"
                                    :current-title="forumData.title || ''"
                                    :current-last-edit-at="forumData.last_edit_at || ''"
                                />

                                <div v-if="forumData.files_urls && forumData.files_urls.length > 0" class="shrink-0 bg-white rounded-xl shadow-sm border border-gray-200 p-6">
                                    <h3 class="text-xl font-bold text-gray-900 mb-4 flex items-center">
                                        <Icon icon="mdi:file-image" class="text-blue-600 mr-2" />
                                        附件<span class="text-blue-500">文件</span>
                                    </h3>
                                    <div class="grid grid-cols-2 md:grid-cols-3 gap-4">
                                        <div v-for="(url, index) in forumData.files_urls" :key="index" class="relative group">
                                            <a :href="attachmentUrl(url, index) || undefined" target="_blank" rel="noopener noreferrer" class="block aspect-square bg-gray-100 rounded-lg overflow-hidden hover:shadow-md transition-shadow">
                                                <img v-if="attachmentUrl(url, index) && isImageUrl(url)" :src="attachmentUrl(url, index)" loading="lazy" :alt="`附件${index + 1}`" class="w-full h-full object-cover" />
                                                <div v-else class="w-full h-full flex items-center justify-center">
                                                    <Icon icon="mdi:file" class="text-4xl text-gray-400" />
                                                </div>
                                            </a>
                                        </div>
                                    </div>
                                </div>

                                <div v-if="forumData.emotion !== null && forumData.emotion !== undefined" class="shrink-0 bg-white rounded-xl shadow-sm border border-gray-200 p-6">
                                    <h3 class="text-xl font-bold text-gray-900 mb-4 flex items-center">
                                        <Icon icon="mdi:emoticon-happy-outline" class="text-amber-600 mr-2" />
                                        情感<span class="text-blue-500">分析</span>
                                    </h3>
                                    <div class="space-y-4">
                                        <div class="flex items-center justify-between">
                                            <span class="text-sm text-gray-600">情感分数</span>
                                            <span class="text-2xl font-bold" :class="getEmotionColor(forumData.emotion)">
                                                {{ forumData.emotion.toFixed(2) }}
                                            </span>
                                        </div>
                                        <div class="relative h-4 bg-gray-200 rounded-full overflow-hidden">
                                            <div class="absolute inset-0 flex">
                                                <div class="w-1/2 bg-red-200"></div>
                                                <div class="w-1/2 bg-green-200"></div>
                                            </div>
                                            <div
                                                class="absolute top-0 bottom-0 w-1 bg-gray-800 transition-all duration-300"
                                                :style="{ left: `${(forumData.emotion + 1) * 50}%` }"
                                            ></div>
                                        </div>
                                        <div class="flex justify-between text-sm text-gray-500">
                                            <span>消极（-1）</span>
                                            <span>中性（0）</span>
                                            <span>积极（1）</span>
                                        </div>
                                    </div>
                                </div>

                                <div v-if="forumData.political_bias && forumData.political_bias.length > 0" class="shrink-0 bg-white rounded-xl shadow-sm border border-gray-200 p-6">
                                    <h3 class="text-xl font-bold text-gray-900 mb-4 flex items-center">
                                        <Icon icon="mdi:scale-balance" class="text-purple-600 mr-2" />
                                        政治<span class="text-blue-500">倾向</span>
                                    </h3>
                                    <div class="flex flex-wrap gap-2">
                                        <el-tag v-for="bias in forumData.political_bias" :key="bias" type="warning" size="large">
                                            {{ bias }}
                                        </el-tag>
                                    </div>
                                </div>

                                <div v-if="forumData.confidence !== null && forumData.confidence !== undefined" class="shrink-0 bg-white rounded-xl shadow-sm border border-gray-200 p-6">
                                    <h3 class="text-xl font-bold text-gray-900 mb-4 flex items-center">
                                        <Icon icon="mdi:shield-check" class="text-green-600 mr-2" />
                                        置信<span class="text-blue-500">度</span>
                                    </h3>
                                    <div v-if="forumData.confidence === 0" class="flex items-center space-x-3 p-4 bg-red-50 rounded-lg border border-red-200">
                                        <Icon icon="mdi:alert-circle" class="text-red-600 text-3xl" />
                                        <div>
                                            <p class="font-bold text-red-900">零信任模式</p>
                                            <p class="text-sm text-red-600">此内容处于零信任状态</p>
                                        </div>
                                    </div>
                                    <div v-else class="space-y-4">
                                        <div class="flex items-center justify-between">
                                            <span class="text-sm text-gray-600">置信度分数</span>
                                            <span class="text-2xl font-bold text-green-600">
                                                {{ (forumData.confidence * 100).toFixed(0) }}%
                                            </span>
                                        </div>
                                        <div class="h-4 bg-gray-200 rounded-full overflow-hidden">
                                            <div
                                                class="h-full bg-linear-to-r from-green-500 to-emerald-400 rounded-full transition-all duration-300"
                                                :style="{ width: `${forumData.confidence * 100}%` }"
                                            ></div>
                                        </div>
                                    </div>
                                </div>

                                <div v-if="forumData.subjective_rating !== null && forumData.subjective_rating !== undefined" class="shrink-0 bg-white rounded-xl shadow-sm border border-gray-200 p-6">
                                    <h3 class="text-xl font-bold text-gray-900 mb-4 flex items-center">
                                        <Icon icon="mdi:star" class="text-amber-600 mr-2" />
                                        主观<span class="text-blue-500">评分</span>
                                    </h3>
                                    <div class="flex items-center space-x-4">
                                        <el-rate
                                            v-model="forumData.subjective_rating"
                                            disabled
                                            show-score
                                            :max="10"
                                            size="large"
                                        />
                                        <span class="text-3xl font-bold text-gray-900">{{ forumData.subjective_rating }}/10</span>
                                    </div>
                                </div>
                            </div>
                        </template>

                        <template #right>
                            <div class="detail-right-panels flex min-w-0 gap-0 h-full min-h-0 w-full">
                                <div
                                    class="detail-right-panel-content flex-1 min-w-0 flex flex-col min-h-0 h-full bg-white rounded-l-xl shadow-sm border border-gray-200 border-r-0 overflow-hidden"
                                >
                                    <ArticleDetailInfoPanel
                                        v-show="rightPanel === 'info'"
                                        :keywords="forumData.keywords"
                                        :entities="forumData.entities"
                                        :agent-options="analyzeOptions"
                                        :default-injection-param="defaultInjectionParam"
                                        :analyzing="analyzing"
                                        :is-priority-target="isPriorityTarget"
                                        :selected-keywords="selectedKeywords"
                                        :keyword-colors="keywordColors"
                                        :selected-entity-keys="selectedEntityKeys"
                                        :entity-colors="entityColors"
                                        :set-keyword-ref="setKeywordRef"
                                        :set-entity-ref="setEntityRef"
                                        @started="handleAgentStarted"
                                        @export="handleExport"
                                        @toggle-priority="togglePriorityTarget"
                                        @toggle-keyword="toggleKeyword"
                                        @toggle-entity="toggleEntity"
                                    />
                                    <RelatedFiles v-if="rightPanel === 'files' && !isMobile && hasFiles"
                                        :items="related" :busy="filesBusy" :failed="filesFailed" :allow-detach="canDetach"
                                        @changed="loadForumDetail" @retry="reloadFiles" />
                                    <ArticleDetailAnalysisPanel
                                        v-show="rightPanel === 'analysis'"
                                        :session-id="activeSessionId"
                                    :task-id="agentSession?.task_id"
                                    v-model:auto-approve="autoApprove"
                                    :can-pause="statusRaw === 'running'"
                                    :can-resume="Boolean(canResume)"
                                        :timeline-items="timelineItems"
                                        :register-events-scroll-el="registerEventsScrollEl"
                                        :on-events-scroll="onEventsScroll"
                                        :history-loading="historyLoading"
                                        :has-more-history="hasMoreHistory"
                                        @load-older="loadOlderEvents"
                                        v-model:user-prompt="userPrompt"
                                        :send-loading="sendLoading"
                                        :cancel-loading="cancelLoading"
                                        :can-send-message="canSendMessage"
                                        :can-cancel="canCancel"
                                        :sse-connected="sseConnected"
                                        :status-label="agentStatusLabel"
                                        :status-tag-type="agentStatusTagType"
                                        :todos="todos"
                                        :todo-status-icon="todoStatusIcon"
                                        :todo-status-icon-color="todoStatusIconColor"
                                        @open-fullscreen="openAnalysisFullscreen"
                                        @send="sendMessage"
                                        @cancel="cancelAgentTask"
                                    />
                                </div>
                                <DetailRightActivityRail
                                    v-model="rightPanel"
                                    :items="rightRailItems"
                                    class="h-full shrink-0"
                                />
                            </div>
                        </template>
                    </ArticleDetailWorkbench>
                </div>
            </section>
            </div>

            <section
                v-if="forumData.thread_type === 'thread'"
                class="shrink-0 bg-gray-50 pb-6"
            >
                <div class="w-full px-4 sm:px-6 lg:px-8">
                    <ForumDetailCommentsSection
                        :featured-comments="featuredComments"
                        :featured-total="featuredTotal"
                        :featured-loading="featuredLoading"
                        v-model:featured-page="featuredPage"
                        :comment-list="commentList"
                        :comment-total="commentTotal"
                        :comment-loading="commentLoading"
                        v-model:comment-page="commentPage"
                        :get-confidence-info="getConfidenceInfo"
                    />
                </div>
            </section>
        </div>

        <MobileDetailActions
            v-if="isMobile && forumData && !loading && !error"
            :entity="{ ...forumData, entity_type: 'forum' }"
            :is-priority-target="isPriorityTarget"
            :highlight-loading="highlightLoading"
            :analyzing="analyzing"
            :agent-options="analyzeOptions"
            :default-injection-param="defaultInjectionParam"
            @toggle-priority="togglePriorityTarget"
            @started="handleAgentStarted"
        />

        <el-dialog
            v-model="showHighlightDialog"
            title="设置重点目标"
            :width="isMobile ? 'calc(100vw - 24px)' : '500px'"
            :close-on-click-modal="false"
        >
            <el-form :model="highlightForm" label-width="100px" :label-position="isMobile ? 'top' : 'right'">
                <el-form-item label="标记理由">
                    <el-input
                        v-model="highlightForm.reason"
                        type="textarea"
                        :rows="4"
                        placeholder="请输入标记理由（可选）"
                        maxlength="500"
                        show-word-limit
                    />
                </el-form-item>
            </el-form>
            <template #footer>
                <el-button @click="showHighlightDialog = false">取消</el-button>
                <el-button type="primary" @click="confirmSetHighlight" :loading="highlightLoading">确定</el-button>
            </template>
        </el-dialog>

        <MarkingToolbar
            :mobile="isMobile"
            :visible="toolbarVisible"
            :position="toolbarPosition"
            :available-styles="availableStyles"
            :selected-style="selectedStyle"
            @style-select="handleStyleSelect"
            @create="handleCreateMarking"
        />

        <el-dialog
            v-model="showApprovalDialog"
            :title="approvalDialogTitle"
            :width="isMobile ? 'calc(100vw - 24px)' : '760px'"
            :top="isMobile ? '4vh' : '15vh'"
            :close-on-click-modal="false"
            :show-close="!canApprove"
            @closed="onApprovalDialogClosed"
        >
            <div v-if="pendingApproval">
                <p class="text-gray-600 mb-4">Agent 请求执行以下操作，请选择批准或拒绝：</p>
                <p v-if="!canApprove" class="text-amber-700">当前账号仅可查看，不能审批此请求。</p>
                <AgentApprovalPanel :approval="pendingApproval" />
                <div v-if="showRejectReason" class="mt-4 pt-4 border-t border-gray-100">
                    <p class="text-sm text-gray-600 mb-2">拒绝理由（可选）</p>
                    <el-input
                        v-model="approvalReason"
                        type="textarea"
                        :autosize="{ minRows: 2, maxRows: 4 }"
                        placeholder="请填写拒绝原因"
                        resize="none"
                    />
                </div>
            </div>
            <template #footer>
                <el-button v-if="!canApprove" @click="showApprovalDialog = false">关闭</el-button>
                <template v-else-if="showRejectReason">
                    <el-button @click="cancelRejectFlow" :disabled="approvalLoading">返回</el-button>
                    <el-button type="danger" :disabled="!canApprove" @click="submitApprovalDecision('reject')" :loading="approvalLoading">确认拒绝</el-button>
                </template>
                <template v-else>
                    <el-button type="danger" :disabled="!canApprove" @click="showRejectReason = true" :loading="approvalLoading">拒绝</el-button>
                    <el-button type="primary" :disabled="!canApprove" @click="submitApprovalDecision('approve')" :loading="approvalLoading">批准</el-button>
                </template>
            </template>
        </el-dialog>
    </div>
</template>

<script setup>
import RelatedFiles from '@/components/files/RelatedFiles.vue'
import { useManagedFiles } from '@/composables/useManagedFiles'
import { bindHtml } from '@/utils/managedMedia'
import AddToEvidenceButton from '@/components/evidence/AddToEvidenceButton.vue'
import MobileDetailHeader from '@/components/detail/MobileDetailHeader.vue'
import MobileDetailActions from '@/components/detail/MobileDetailActions.vue'
import MobileSafeEditor from '@/components/detail/MobileSafeEditor.vue'
import MobileReadingFormat from '@/components/detail/MobileReadingFormat.vue'
import { useMobileViewport } from '@/composables/useMobileViewport'
import { ref, computed, onMounted, watch, nextTick, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Icon } from '@iconify/vue'
import Header from '@/components/Header.vue'
import DetailPageHeader from '@/components/page-header/DetailPageHeader.vue'
import MonacoEditor from '@/components/MonacoEditor.vue'
import ArticleDetailWorkbench from '@/components/detail/ArticleDetailWorkbench.vue'
import ForumDetailCommentsSection from '@/components/detail/ForumDetailCommentsSection.vue'
import MarkingToolbar from '@/components/marking/MarkingToolbar.vue'
import MarkingConnector from '@/components/marking/MarkingConnector.vue'
import KeywordConnector from '@/components/keyword/KeywordConnector.vue'
import Timeline from '@/components/Timeline.vue'
import DetailRightActivityRail from '@/components/detail/DetailRightActivityRail.vue'
import ArticleDetailInfoPanel from '@/components/detail/ArticleDetailInfoPanel.vue'
import ArticleDetailAnalysisPanel from '@/components/detail/ArticleDetailAnalysisPanel.vue'
import AgentApprovalPanel from '@/components/agent/approval/AgentApprovalPanel.vue'
import { useAgentSessionStream } from '@/composables/useAgentSessionStream'
import { forumApi } from '@/api/forum'
import { agentApi } from '@/api/agent'
import { ElMessage } from 'element-plus'
import { useSafeContentSave } from '@/composables/useSafeContentSave'
import { formatDateTime } from '@/utils/action'
import { hasPerm } from '@/utils/permissionKit'
import { PERM } from '@/utils/permissions'
import { convertRelativeLinks } from '@/utils/linkProcessor'
import { useMarkingHandler } from '@/composables/useMarkingHandler'
import { useHighlight } from '@/composables/useHighlight'
import { useKeywordHighlight } from '@/composables/useKeywordHighlight'
import { useEntityHighlight } from '@/composables/useEntityHighlight'
import { useMinLg } from '@/composables/useMinLg'
import {
    FORUM_DETAIL_PANE_DEFAULTS,
    FORUM_DETAIL_PANE_STORAGE_KEY,
} from '@/utils/useSplitpanesPersistence'
const route = useRoute()
const router = useRouter()
const uuid = computed(() => route.params.uuid)
const { isMobile } = useMobileViewport()
const mobilePanel = ref('')

const forumData = ref(null)
const loading = ref(false)
const error = ref(null)
const { isLgUp: workbenchHeightEnabled } = useMinLg()

const rightPanel = ref('info')
const { items: related, busy: filesBusy, failed: filesFailed, mapping, reload: reloadFiles } =
    useManagedFiles(() => 'forum', forumData)
const hasFiles = computed(() => filesFailed.value || related.value.some(item =>
    item.file || ['metadata_only', 'failed', 'restricted'].includes(item.reference.archive_status)))
watch([hasFiles, isMobile], ([available, mobile]) => {
    if ((!available || mobile) && rightPanel.value === 'files') rightPanel.value = 'info'
})
const rightRailItems = computed(() => [
    { key: 'info', icon: 'mdi:information-outline', label: '信息栏' },
    { key: 'analysis', icon: 'mdi:brain', label: '分析框' },
    ...(!isMobile.value && hasFiles.value ? [{ key: 'files', icon: 'mdi:paperclip', label: '相关文件' }] : []),
])

const activeSessionId = ref('')
const activeAgentId = ref('')

/** """镜像的论坛附件可复用本楼层相同文件的正文位置。""" */
function attachmentUrl(raw, index) {
    const id = forumData.value.uuid
    const selected = mapping.value.bind(id, 'files_urls', '[' + index + ']', raw)
    return selected === raw ? mapping.value.bind(id, 'safe_raw_content', '', raw, true) : selected
}

const forumEntityUuid = computed(() => forumData.value?.uuid || '')
const forumEntityType = computed(() => forumData.value?.entity_type || 'forum')

const canApprove = computed(() => hasPerm(PERM.operations.agent.approval.execute))
const agentStream = useAgentSessionStream({
    sessionId: activeSessionId,
    agentId: activeAgentId,
    entityUuid: forumEntityUuid,
    entityType: forumEntityType,
})

const {
    userPrompt,
    autoApprove,
    session: agentSession,
    statusRaw,
    canResume,
    sendLoading,
    cancelLoading,
    todos,
    timelineItems,
    hasMoreHistory,
    historyLoading,
    loadOlderEvents,
    sseConnected,
    showApprovalDialog,
    pendingApproval,
    approvalReason,
    showRejectReason,
    approvalLoading,
    approvalDialogTitle,
    registerEventsScrollEl,
    scrollEventsToBottom,
    onEventsScroll,
    statusLabel: agentStatusLabel,
    statusTagType: agentStatusTagType,
    canSendMessage,
    canCancel,
    todoStatusIcon,
    todoStatusIconColor,
    disconnectSSE,
    startStreamForSession,
    sendMessage,
    cancel: cancelAgentTask,
    cancelRejectFlow,
    submitApprovalDecision,
    onApprovalDialogClosed,
} = agentStream

const activeTab = ref('clean')
const isContentFullscreen = ref(false)
const analyzing = ref(false)
const editableSafeRawContent = ref('')
const rawEditorRef = ref(null)
const safeRawEditorRef = ref(null)
const cleanContentRef = ref(null)
const renderedContentRef = ref(null)
const translateContentRef = ref(null)

const {
  selectedEntityKeys,
  entityTagRefs,
  entityColors,
  setEntityRef,
  toggleEntity,
  buildEntityHighlightLayer,
} = useEntityHighlight()

const {
  selectedKeywords,
  keywordTagRefs,
  keywordColors,
  setKeywordRef,
  toggleKeyword,
  applyRenderedKeywordHighlight,
  getHighlightedPlainText,
} = useKeywordHighlight({
  getCleanContent: () => forumData.value?.clean_content,
  getTranslateContent: () => forumData.value?.translate_content,
  renderedContentRef,
  activeTab
})

const entityHighlightLayers = computed(() => {
  const layer = buildEntityHighlightLayer()
  return layer ? [layer] : []
})

const highlightedCleanContent = computed(() =>
  getHighlightedPlainText(() => forumData.value?.clean_content, entityHighlightLayers.value)
)

const highlightedTranslateContent = computed(() =>
  getHighlightedPlainText(() => forumData.value?.translate_content, entityHighlightLayers.value)
)

function applyContentHighlights() {
  applyRenderedKeywordHighlight(entityHighlightLayers.value)
}

function handlePaneResized() {
    nextTick(() => {
        rawEditorRef.value?.layout?.()
        safeRawEditorRef.value?.layout?.()
    })
}

/** 按 Escape 退出帖子内容全屏。 */
function handleContentFullscreenKeydown(event) {
    if (event.key === 'Escape' && isContentFullscreen.value) isContentFullscreen.value = false
}

const {
    currentRegion,
    activeMarkingId,
    toolbarVisible,
    toolbarPosition,
    availableStyles,
    selectedStyle,
    getMarkingsByRegion,
    getSortedMarkingsByRegion,
    handleCleanContentMouseUp,
    handleRenderedContentMouseUp,
    handleTranslateContentMouseUp,
    handleStyleSelect,
    handleCreateMarking,
    handleUpdateMarking,
    handleDeleteMarking,
    handleMarkingHover,
    handleTabChange,
    loadMarkings,
    clearAllMarkings,
    setupEventListeners,
    cleanupEventListeners
} = useMarkingHandler({
    cleanContentRef,
    renderedContentRef,
    translateContentRef,
    activeTab,
    entityUuid: uuid,
    entityType: 'forum'
})

const featuredComments = ref([])
const commentList = ref([])
const featuredLoading = ref(false)
const commentLoading = ref(false)
const featuredPage = ref(1)
const commentPage = ref(1)
const featuredTotal = ref(0)
const commentTotal = ref(0)
let detailRequest = 0
let featuredRequest = 0
let commentRequest = 0

const loadForumDetail = async () => {
    const requestId = ++detailRequest
    const requestedUuid = uuid.value
    isContentFullscreen.value = false
    clearAllMarkings()
    activeMarkingId.value = null
    loading.value = true
    error.value = null

    try {
        const response = await forumApi.getForumDetail(requestedUuid)
        if (requestId !== detailRequest || requestedUuid !== uuid.value) return
        if (response.code === 0) {
            forumData.value = response.data

            if (forumData.value.safe_raw_content && forumData.value.url) {
                editableSafeRawContent.value = convertRelativeLinks(
                    forumData.value.safe_raw_content,
                    forumData.value.url
                )
            } else if (forumData.value.safe_raw_content) {
                editableSafeRawContent.value = forumData.value.safe_raw_content
            }

            if (forumData.value.clean_content) {
                activeTab.value = 'clean'
            } else if (forumData.value.safe_raw_content) {
                activeTab.value = 'rendered'
            } else {
                activeTab.value = 'empty'
            }

            if (forumData.value.thread_type === 'thread' && forumData.value.platform && forumData.value.source_id) {
                await Promise.all([
                    loadFeaturedComments(),
                    loadComments()
                ])
            }

            await nextTick()
            if (requestId !== detailRequest || requestedUuid !== uuid.value) return
            loadMarkings()
        } else {
            error.value = response.message || '加载帖子详情失败'
        }
    } catch (err) {
        if (requestId !== detailRequest || requestedUuid !== uuid.value) return
        if (err.code === 240451) {
            forumData.value = null
            error.value = err.message
            return
        }
        console.error('加载帖子详情失败:', err)
        error.value = '加载帖子详情失败，请稍后重试'
    } finally {
        if (requestId === detailRequest) loading.value = false
    }
}

const {
    showHighlightDialog,
    highlightLoading,
    highlightForm,
    isPriorityTarget,
    togglePriorityTarget,
    confirmSetHighlight
} = useHighlight({
    entityType: 'forum',
    getData: () => forumData.value,
    reloadData: loadForumDetail,
    withDialog: true
})

const analyzeOptions = ref([])

const defaultInjectionParam = computed(() => ({
    entity_uuid: forumData.value?.uuid || '',
    entity_type: forumData.value?.entity_type || 'forum',
}))

const loadAnalyzeOptions = async () => {
    try {
        const res = await agentApi.getAgentsConfigList()
        const list = res?.data || []
        analyzeOptions.value = list.map(item => ({ label: item.name, value: item.id }))
    } catch (e) {
        analyzeOptions.value = []
    }
}

const isValidMetric = (value) => value !== null && value !== undefined && value !== -1

const hasForumInfoTags = computed(() => {
    const tags = forumData.value?.tags
    return Array.isArray(tags) && tags.length > 0
})

const showForumTimeline = computed(
    () => Boolean(forumData.value?.entity_type && forumData.value?.source_id),
)

const hasCenterBottomExtraCards = computed(() => {
    const d = forumData.value
    if (!d) return false
    if (d.files_urls?.length) return true
    if (d.emotion !== null && d.emotion !== undefined) return true
    if (d.political_bias?.length) return true
    if (d.confidence !== null && d.confidence !== undefined) return true
    if (d.subjective_rating !== null && d.subjective_rating !== undefined) return true
    return false
})

const forumInfoItems = computed(() => {
    const d = forumData.value
    if (!d) return []

    /** @type {{ key: string, label: string, value: string, to?: string, mono?: boolean, breakAll?: boolean }[]} */
    const items = []

    const push = (item) => {
        if (item.value !== undefined && item.value !== null && item.value !== '') {
            items.push(item)
        }
    }

    push({
        key: 'author',
        label: '作者',
        value: d.author_name || d.author_id || '未知',
        to: d.author_uuid ? `/user/${d.author_uuid}` : undefined,
    })
    push({
        key: 'platform',
        label: '来源平台',
        value: d.platform || '未知',
        to: d.platform_uuid ? `/details/platform/${d.platform_uuid}` : undefined,
    })
    if (d.publish_at) {
        push({ key: 'publish_at', label: '发布时间', value: formatDateTime(d.publish_at) })
    }
    if (d.crawled_at) {
        push({ key: 'crawled_at', label: '采集时间', value: formatDateTime(d.crawled_at) })
    }
    if (d.topic_id) {
        push({ key: 'topic_id', label: '主题ID', value: String(d.topic_id), mono: true, breakAll: true })
    }
    if (d.parent_id) {
        push({ key: 'parent_id', label: '父ID', value: String(d.parent_id), mono: true, breakAll: true })
    }
    if (isValidMetric(d.comments)) {
        push({ key: 'comments', label: '评论', value: d.comments.toLocaleString() })
    }
    if (isValidMetric(d.views)) {
        push({ key: 'views', label: '浏览', value: d.views.toLocaleString() })
    }
    if (d.topic_thread_uuid && d.thread_type !== 'thread') {
        push({
            key: 'topic_thread',
            label: '主贴',
            value: '查看主贴',
            to: `/details/forum/${d.topic_thread_uuid}`,
        })
    }
    if (isValidMetric(d.likes)) {
        push({ key: 'likes', label: '点赞', value: d.likes.toLocaleString() })
    }
    if (isValidMetric(d.dislikes)) {
        push({ key: 'dislikes', label: '点踩', value: d.dislikes.toLocaleString() })
    }
    if (isValidMetric(d.collections)) {
        push({ key: 'collections', label: '收藏', value: d.collections.toLocaleString() })
    }
    if (d.language) {
        push({ key: 'language', label: '语言', value: d.language })
    }
    if (d.entity_type) {
        push({ key: 'entity_type', label: '实体类型', value: d.entity_type })
    }
    if (d.data_version) {
        push({ key: 'data_version', label: '数据版本', value: `v${d.data_version}` })
    }
    if (d.source_id) {
        push({ key: 'source_id', label: '来源ID', value: String(d.source_id), mono: true, breakAll: true })
    }
    if (d.last_edit_at) {
        push({ key: 'last_edit_at', label: '最后编辑', value: formatDateTime(d.last_edit_at) })
    }
    if (d.update_at) {
        push({ key: 'update_at', label: '更新时间', value: formatDateTime(d.update_at) })
    }
    if (d.highlighted_at) {
        push({ key: 'highlighted_at', label: '标记时间', value: formatDateTime(d.highlighted_at) })
    }
    if (d.highlight_reason) {
        push({ key: 'highlight_reason', label: '标记理由', value: d.highlight_reason, breakAll: true })
    }

    return items
})

const { savingContent, safePreview, handleSaveSafeContent } = useSafeContentSave(forumApi, uuid, forumData, editableSafeRawContent)
const readingPreview = computed(() => bindHtml(safePreview.value, mapping.value, forumData.value))
const canDetach = computed(() => {
    const current = forumData.value
    if (savingContent.value || current?.safe_content_version?.length !== 32) return false
    const original = current.safe_raw_content || ''
    return editableSafeRawContent.value === original || editableSafeRawContent.value === convertRelativeLinks(original, current.url)
})

const handleFormat = async () => {
    if (activeTab.value === 'safe-raw' && safeRawEditorRef.value) {
        await safeRawEditorRef.value.formatDocument()
    }
}

const getThreadTypeTag = (type) => {
    const typeMap = {
        'thread': 'primary',
        'comment': 'info',
        'featured': 'warning'
    }
    return typeMap[type] || ''
}

const getThreadTypeText = (type) => {
    const typeMap = {
        'thread': '主贴',
        'comment': '评论',
        'featured': '点评'
    }
    return typeMap[type] || type
}

const getStatusFlagText = (flag) => {
    const textMap = {
        'stickied': '置顶',
        'essence': '精华',
        'locked': '锁定',
        'solved': '已解决'
    }
    return textMap[flag] || flag
}

const getEmotionColor = (emotion) => {
    if (emotion < -0.3) return 'text-red-600'
    if (emotion > 0.3) return 'text-green-600'
    return 'text-gray-600'
}

const getConfidenceInfo = (confidence) => {
    if (confidence === 0) {
        return { text: '零信任', type: 'danger' }
    } else if (confidence > 0 && confidence <= 0.4) {
        return { text: '低', type: 'info' }
    } else if (confidence > 0.4 && confidence <= 0.7) {
        return { text: '中', type: '' }
    } else {
        return { text: '高', type: 'warning' }
    }
}

const loadFeaturedComments = async () => {
    if (!forumData.value?.platform || !forumData.value?.source_id) return

    const requestId = ++featuredRequest
    const requestedUuid = uuid.value
    featuredLoading.value = true
    try {
        const response = await forumApi.getComments({
            platform: forumData.value.platform,
            source_id: forumData.value.source_id,
            thread_type: 'featured',
            page: featuredPage.value,
            page_size: 10
        })

        if (requestId !== featuredRequest || requestedUuid !== uuid.value) return
        if (response.code === 0 && response.data) {
            featuredComments.value = response.data.items || []
            featuredTotal.value = response.data.total || 0
        }
    } catch (err) {
        if (requestId !== featuredRequest || requestedUuid !== uuid.value) return
        console.error('加载点评失败:', err)
        featuredComments.value = []
        featuredTotal.value = 0
    } finally {
        if (requestId === featuredRequest) featuredLoading.value = false
    }
}

const loadComments = async () => {
    if (!forumData.value?.platform || !forumData.value?.source_id) return

    const requestId = ++commentRequest
    const requestedUuid = uuid.value
    commentLoading.value = true
    try {
        const response = await forumApi.getComments({
            platform: forumData.value.platform,
            source_id: forumData.value.source_id,
            thread_type: 'comment',
            page: commentPage.value,
            page_size: 10
        })

        if (requestId !== commentRequest || requestedUuid !== uuid.value) return
        if (response.code === 0 && response.data) {
            commentList.value = response.data.items || []
            commentTotal.value = response.data.total || 0
        }
    } catch (err) {
        if (requestId !== commentRequest || requestedUuid !== uuid.value) return
        console.error('加载回复失败:', err)
        commentList.value = []
        commentTotal.value = 0
    } finally {
        if (requestId === commentRequest) commentLoading.value = false
    }
}

const isImageUrl = (url) => {
    if (!url) return false
    const imageExtensions = ['.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp', '.svg']
    const lowerUrl = url.toLowerCase()
    return imageExtensions.some(ext => lowerUrl.includes(ext))
}

async function handleAgentStarted({ agentId, sessionId }) {
    analyzing.value = true
    try {
        activeSessionId.value = String(sessionId)
        activeAgentId.value = String(agentId)
        rightPanel.value = 'analysis'
        if (isMobile.value) mobilePanel.value = 'analysis'
        syncAgentSessionQuery()
        await startStreamForSession({ loadDetail: true })
    } finally {
        analyzing.value = false
    }
}

const handleExport = () => {
    ElMessage.info('功能开发中')
}

function syncAgentSessionQuery() {
    const q = { ...route.query }
    if (activeSessionId.value) {
        q.agent_session = activeSessionId.value
        q.agent_id = activeAgentId.value
    } else {
        delete q.agent_session
        delete q.agent_id
    }
    router.replace({ query: q })
}

function restoreAgentSessionFromQuery() {
    const sid = route.query.agent_session
    const aid = route.query.agent_id
    if (!sid || !aid) return
    activeSessionId.value = String(sid)
    activeAgentId.value = String(aid)
    rightPanel.value = 'analysis'
    startStreamForSession({ loadDetail: true })
}

watch(rightPanel, async (panel) => {
    if (panel === 'analysis') {
        await nextTick()
        scrollEventsToBottom(true)
    }
})

watch(isMobile, async () => {
    isContentFullscreen.value = false
    mobilePanel.value = ''
    clearAllMarkings()
    activeMarkingId.value = null
    await nextTick()
    if (loading.value || error.value) return
    loadMarkings()
    applyContentHighlights()
})

let previousBodyOverflow = ''

watch(isContentFullscreen, (fullscreen) => {
    if (fullscreen) {
        previousBodyOverflow = document.body.style.overflow
        document.body.style.overflow = 'hidden'
    } else {
        document.body.style.overflow = previousBodyOverflow
    }
    handlePaneResized()
})

function openAnalysisFullscreen() {
    if (!activeSessionId.value) return
    router.push({
        path: `/agent/analysis/${activeSessionId.value}`,
        query: {
            agent_id: activeAgentId.value,
            injection_param: JSON.stringify({
                entity_uuid: forumData.value?.uuid || '',
                entity_type: forumData.value?.entity_type || 'forum',
            }),
        },
    })
}

watch(() => route.params.uuid, () => {
    featuredRequest += 1
    commentRequest += 1
    forumData.value = null
    featuredPage.value = 1
    commentPage.value = 1
    featuredComments.value = []
    commentList.value = []
    featuredTotal.value = 0
    commentTotal.value = 0
    featuredLoading.value = false
    commentLoading.value = false
    disconnectSSE()
    activeSessionId.value = ''
    activeAgentId.value = ''
    rightPanel.value = 'info'
    mobilePanel.value = ''
    syncAgentSessionQuery()
    loadForumDetail()
}, { immediate: false })

watch(featuredPage, () => {
    loadFeaturedComments()
})

watch(commentPage, () => {
    loadComments()
})

watch(activeTab, async (newTab, oldTab) => {
    if (newTab === 'raw' && rawEditorRef.value && forumData.value?.raw_content) {
        await nextTick()
        await rawEditorRef.value.formatDocument()
    }
    await handleTabChange(newTab, oldTab)
})

watch([activeTab, selectedKeywords, selectedEntityKeys], () => {
    applyContentHighlights()
}, { deep: true })
watch(readingPreview, () => {
    if (activeTab.value === 'rendered') applyContentHighlights()
})

onMounted(() => {
    loadForumDetail()
    loadAnalyzeOptions()
    setupEventListeners()
    restoreAgentSessionFromQuery()
    window.addEventListener('keydown', handleContentFullscreenKeydown)
    document.addEventListener('selectionchange', handleMobileSelectionChange)
})

onUnmounted(() => {
    detailRequest += 1
    featuredRequest += 1
    commentRequest += 1
    clearAllMarkings()
    if (isContentFullscreen.value) document.body.style.overflow = previousBodyOverflow
    window.removeEventListener('keydown', handleContentFullscreenKeydown)
    document.removeEventListener('selectionchange', handleMobileSelectionChange)
    cleanupEventListeners()
    disconnectSSE()
})
/** """处理手机长按正文和拖动选区后的批注操作。""" */
function handleMobileSelectionChange() {
    if (!isMobile.value) return
    if (activeTab.value === 'clean') handleCleanContentMouseUp()
    else if (activeTab.value === 'rendered') handleRenderedContentMouseUp()
    else if (activeTab.value === 'translate') handleTranslateContentMouseUp()
}
</script>

<style scoped>
.mobile-reading-page { background: #fff; }
.mobile-reading-page .detail-workbench-wrap > section { padding: 0; }
.mobile-reading-page .detail-workbench-wrap > section > div { padding: 0; }
.mobile-reading-page .forum-content-panel { border: 0; border-radius: 0; box-shadow: none; padding: 8px 20px 28px; }
.mobile-reading-page .forum-tabs :deep(.el-tabs__header) { display: none; }
.mobile-reading-page .forum-tabs :deep(.el-tabs__content),
.mobile-reading-page .forum-tabs :deep(.el-tab-pane) { height: auto; overflow: visible; }
.mobile-reading-page .forum-tabs :deep(.el-tab-pane) { font-size: 17px; line-height: 1.85; overflow-wrap: anywhere; }
.mobile-reading-page .forum-tabs :deep(pre) { font-family: inherit; font-size: 17px; line-height: 1.85; overflow-wrap: anywhere; white-space: pre-wrap; }
.mobile-reading-page .forum-content :deep(table) { display: block; max-width: 100%; overflow-x: auto; }
.mobile-reading-page .forum-content :deep(iframe),
.mobile-reading-page .forum-content :deep(video) { max-width: 100%; }

.forum-content :deep(img) {
    max-width: 100%;
    height: auto;
    border-radius: 8px;
    margin: 1rem 0;
}

.forum-content :deep(a) {
    color: #3b82f6;
    text-decoration: underline;
}

.forum-content :deep(p) {
    margin: 1rem 0;
    line-height: 1.8;
}

.forum-content :deep(h1),
.forum-content :deep(h2),
.forum-content :deep(h3),
.forum-content :deep(h4),
.forum-content :deep(h5),
.forum-content :deep(h6) {
    font-weight: bold;
    margin: 1.5rem 0 1rem 0;
}

.prose pre {
    background: transparent;
    padding: 0;
    margin: 0;
    font-family: inherit;
}

.forum-tabs {
    display: flex;
    flex-direction: column;
}

.forum-tabs :deep(.el-tabs__header) {
    flex-shrink: 0;
}

.forum-tabs :deep(.el-tabs__content) {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
}

.forum-tabs :deep(.el-tab-pane) {
    height: 100%;
    overflow-y: auto;
}

.forum-tabs :deep(.monaco-editor-container) {
    min-height: 20rem;
    height: 100%;
}

.forum-tabs :deep(.el-tabs__nav-wrap::after) {
    height: 1px;
}

.forum-content-panel--fullscreen {
    position: fixed;
    inset: 0;
    z-index: 1000;
    width: 100vw;
    height: 100dvh;
    max-height: 100dvh;
    border: 0;
    border-radius: 0;
    padding: 1.5rem;
}

.select-text {
    user-select: text;
    -webkit-user-select: text;
    -moz-user-select: text;
    -ms-user-select: text;
}

.marking-container :deep(.marking-target) {
    position: relative;
}

.prose :deep(.marking-target),
.forum-content :deep(.marking-target) {
    overflow: visible !important;
}

:deep(.rough-marking) {
    overflow: visible !important;
}

.marking-container :deep(.keyword-highlight) {
    background-color: rgba(59, 130, 246, 0.25);
    border-radius: 2px;
}

.marking-container :deep(.entity-highlight) {
    background-color: rgba(16, 185, 129, 0.25);
    border-radius: 2px;
}

.prose pre {
    padding-left: 8px;
    padding-right: 8px;
    margin-left: -8px;
    margin-right: -8px;
}
</style>
