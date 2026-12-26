<template>
  <div>
    <Header />
    <MobileWorkbench v-if="isMobile" :active="homeActive" />
    <template v-else>
    <!-- 英雄区域 -->
    <section
      class="relative overflow-hidden bg-linear-to-br from-white to-blue-50 pt-12 pb-16"
    >
      <div class="relative z-10 max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
        <div class="text-center">
          <h1 class="text-4xl md:text-5xl font-bold text-gray-900 mb-4">
            系统<span class="text-blue-500">概览</span>
          </h1>
          <p class="text-xl text-gray-600 max-w-3xl mx-auto mb-8">
            实时监控、分析并展示来自全球数据源的情报信息，为您提供数据驱动的决策支持
          </p>

          <!-- 顶部总结数据 -->
          <div
            v-loading="overviewSummaryLoading"
            class="flex flex-wrap justify-center gap-4 mb-12"
          >
            <div
              class="bg-white rounded-xl p-4 shadow-sm border border-gray-100 flex items-center space-x-3"
            >
              <div
                class="w-10 h-10 bg-blue-100 rounded-lg flex items-center justify-center"
              >
                <Icon icon="mdi:database" class="text-blue-600 text-xl" />
              </div>
              <div>
                <p class="text-sm text-gray-500">数据总量</p>
                <p class="text-xl font-bold text-gray-900">{{ formatSummaryNumber(dataSummary.total) }}</p>
              </div>
            </div>

            <div
              class="bg-white rounded-xl p-4 shadow-sm border border-gray-100 flex items-center space-x-3"
            >
              <div
                class="w-10 h-10 bg-green-100 rounded-lg flex items-center justify-center"
              >
                <Icon icon="mdi:trending-up" class="text-green-600 text-xl" />
              </div>
              <div>
                <p class="text-sm text-gray-500">今日新增</p>
                <p class="text-xl font-bold text-gray-900">{{ formatSummaryNumber(dataSummary.todayNew) }}</p>
              </div>
            </div>

            <div
              class="bg-white rounded-xl p-4 shadow-sm border border-gray-100 flex items-center space-x-3"
            >
              <div
                class="w-10 h-10 bg-cyan-100 rounded-lg flex items-center justify-center"
              >
                <Icon icon="mdi:cloud-download-outline" class="text-cyan-600 text-xl" />
              </div>
              <div>
                <p class="text-sm text-gray-500">今日采集</p>
                <p class="text-xl font-bold text-gray-900">{{ formatSummaryNumber(dataSummary.todayCrawl) }}</p>
              </div>
            </div>

            <div
              class="bg-white rounded-xl p-4 shadow-sm border border-gray-100 flex items-center space-x-3"
            >
              <div
                class="w-10 h-10 bg-amber-100 rounded-lg flex items-center justify-center"
              >
                <Icon icon="mdi:alert-circle" class="text-amber-600 text-xl" />
              </div>
              <div>
                <p class="text-sm text-gray-500">待处理警报</p>
                <p class="text-xl font-bold text-gray-900">{{ dataSummary.alarm }}</p>
              </div>
            </div>

            <div
              class="bg-white rounded-xl p-4 shadow-sm border border-gray-100 flex items-center space-x-3"
            >
              <div
                class="w-10 h-10 bg-purple-100 rounded-lg flex items-center justify-center"
              >
                <Icon icon="mdi:clock" class="text-purple-600 text-xl" />
              </div>
              <div>
                <p class="text-sm text-gray-500">最新数据时间</p>
                <p class="text-xl font-bold text-gray-900">{{ dataSummary.lastUpdate }}</p>
              </div>
            </div>
            <div v-if="dataSummary.messages || dataSummary.channels || dataSummary.groups"
              class="basis-full flex flex-wrap items-center justify-center gap-5 text-sm text-slate-600">
              <span class="inline-flex items-center gap-1.5"><Icon icon="mdi:message-text-outline" class="text-blue-500"/>已收录消息</span>
              <span><b>{{ formatSummaryNumber(dataSummary.messages) }}</b> 条消息</span>
              <span><b>{{ formatSummaryNumber(dataSummary.groups) }}</b> 个群组</span>
              <span><b>{{ formatSummaryNumber(dataSummary.channels) }}</b> 个频道</span>
              <router-link v-if="canOpenMessages" class="text-blue-600" to="/search?platform=Telegram">查看记录 ›</router-link>
            </div>
          </div>
        </div>
      </div>

      <div class="absolute inset-0 pointer-events-none z-0">
        <div class="absolute top-10 right-10 w-64 h-64 bg-blue-200 rounded-full mix-blend-multiply blur-3xl opacity-20"></div>
        <div class="absolute bottom-10 left-10 w-64 h-64 bg-cyan-200 rounded-full mix-blend-multiply blur-3xl opacity-20"></div>
      </div>
    </section>

    <!-- 数据概览 -->
    <section class="py-12 bg-white">
      <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
        <div class="mb-10">
          <h2 class="text-3xl font-bold text-gray-900 mb-2">
            数据<span class="text-blue-500">概览</span>
          </h2>
          <p class="text-gray-600">实时情报数据统计与趋势分析</p>
        </div>

        <div class="grid grid-cols-1 lg:grid-cols-2 gap-8 mb-12">
          <!-- 趋势图表 -->
          <div
            v-loading="overviewTrendLoading"
            class="bg-linear-to-br from-white to-blue-50 rounded-2xl p-6 shadow-sm border border-gray-100"
          >
            <div class="flex justify-between items-center mb-4">
              <h3 class="text-xl font-bold text-gray-900">情报数量趋势</h3>
              <el-radio-group v-model="currentRange" @change="onTrendRangeChange" size="small">
                <el-radio-button label="trend30d">30天</el-radio-button>
                <el-radio-button label="trend90d">90天</el-radio-button>
                <el-radio-button label="trend1y">1年</el-radio-button>
              </el-radio-group>
            </div>

            <div class="h-60">
              <div id="trend-chart" class="w-full h-full"></div>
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

          <!-- 来源分布图表 -->
          <div
            v-loading="overviewPlatformLoading"
            class="bg-linear-to-br from-white to-blue-50 rounded-2xl p-6 shadow-sm border border-gray-100"
          >
            <div class="flex justify-between items-center mb-6">
              <h3 class="text-xl font-bold text-gray-900">情报来源分布</h3>
              <span class="text-sm text-gray-500"
                >数据源:
                <span class="font-bold text-gray-900">{{ platformSourceCount }}个</span></span
              >
            </div>

            <div class="h-80">
              <div id="source-chart" class="w-full h-full"></div>
            </div>
          </div>
        </div>

        <!-- 关键指标 -->
        <div class="grid grid-cols-1 md:grid-cols-3 gap-6">
          <div
            class="bg-linear-to-br from-blue-50 to-white rounded-2xl p-6 shadow-sm border border-gray-100"
          >
            <div class="flex items-center justify-between mb-4">
              <div>
                <p class="text-sm text-gray-500 mb-1">情报报告生成</p>
                <p class="text-3xl font-bold text-gray-900">
                  <span>{{ metrics.report.count }}</span> 份
                </p>
              </div>
              <div
                class="w-12 h-12 bg-blue-100 rounded-xl flex items-center justify-center"
              >
                <Icon icon="mdi:file-document" class="text-blue-600 text-2xl" />
              </div>
            </div>
            <div class="flex items-center justify-between text-sm mb-2">
              <span class="text-gray-600">完成度</span>
              <span class="font-medium text-gray-900"
                >{{ metrics.report.percent }}%</span
              >
            </div>
            <div class="h-2 bg-gray-200 rounded-full overflow-hidden">
              <div id="report-chart" class="h-full"></div>
            </div>
            <div class="mt-3 text-sm text-green-600">
              {{ metrics.report.trend }}
            </div>
          </div>

          <div
            class="bg-linear-to-br from-green-50 to-white rounded-2xl p-6 shadow-sm border border-gray-100"
          >
            <div class="flex items-center justify-between mb-4">
              <div>
                <p class="text-sm text-gray-500 mb-1">系统安全状态</p>
                <p class="text-3xl font-bold text-gray-900">
                  <span>{{ metrics.security.score }}</span> 分
                </p>
              </div>
              <div
                class="w-12 h-12 bg-green-100 rounded-xl flex items-center justify-center"
              >
                <Icon icon="mdi:shield-check" class="text-green-600 text-2xl" />
              </div>
            </div>
            <div class="flex items-center justify-between text-sm mb-2">
              <span class="text-gray-600">健康度</span>
              <span class="font-medium text-gray-900"
                >{{ metrics.security.percent }}%</span
              >
            </div>
            <div class="h-2 bg-gray-200 rounded-full overflow-hidden">
              <div id="security-chart" class="h-full"></div>
            </div>
            <div class="mt-3 text-sm text-green-600">
              {{ metrics.security.status }}
            </div>
          </div>

          <div
            class="bg-linear-to-br from-amber-50 to-white rounded-2xl p-6 shadow-sm border border-gray-100"
          >
            <div class="flex items-center justify-between mb-4">
              <div>
                <p class="text-sm text-gray-500 mb-1">数据处理速度</p>
                <p class="text-3xl font-bold text-gray-900">
                  <span>{{ metrics.speed.time }}</span> 秒
                </p>
              </div>
              <div
                class="w-12 h-12 bg-amber-100 rounded-xl flex items-center justify-center"
              >
                <Icon icon="mdi:speedometer" class="text-amber-600 text-2xl" />
              </div>
            </div>
            <div class="flex items-center justify-between text-sm mb-2">
              <span class="text-gray-600">效率</span>
              <span class="font-medium text-gray-900"
                >{{ metrics.speed.percent }}%</span
              >
            </div>
            <div class="h-2 bg-gray-200 rounded-full overflow-hidden">
              <div id="speed-chart" class="h-full"></div>
            </div>
            <div class="mt-3 text-sm text-amber-600">
              {{ metrics.speed.status }}
            </div>
          </div>
        </div>
      </div>
    </section>

    <!-- 最新情报 -->
    <section class="py-12 bg-gray-50">
      <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
        <div class="flex justify-between items-center mb-10">
          <div>
            <h2 class="text-3xl font-bold text-gray-900 mb-2">
              最新<span class="text-blue-500">情报</span>
            </h2>
            <p class="text-gray-600">按内容最后编辑时间排序，每分钟更新</p>
          </div>
          <div class="flex items-center gap-3">
            <el-button link :loading="latestIntelligenceLoading" @click="fetchLatestIntelligence">
              刷新
              <template #icon><Icon icon="mdi:refresh" /></template>
            </el-button>
            <el-button type="primary" link @click="$router.push({ path: '/search', query: { latest: '1' } })">
              查看更多
              <template #icon><Icon icon="mdi:arrow-right" /></template>
            </el-button>
          </div>
        </div>

        <div v-loading="latestIntelligenceLoading" class="min-h-48 mb-8" aria-live="polite">
          <div v-if="latestIntelligenceError" class="bg-white rounded-xl border border-gray-200 p-10 text-center" role="alert">
            <p class="text-gray-500 mb-3">最新情报加载失败，请稍后重试</p>
            <el-button type="primary" plain @click="fetchLatestIntelligence">重试</el-button>
          </div>
          <el-empty v-else-if="!latestIntelligenceLoading && !latestIntelligence.length" description="暂无包含最后编辑时间的情报" />
          <div v-else class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
            <router-link
              v-for="item in latestIntelligence"
              :key="`${item.entity_type}:${item.uuid}`"
              :to="item.entity_type === 'message' ? entityDetailPath(item) : { name: `${item.entity_type}-detail`, params: { uuid: item.uuid } }"
              class="bg-white rounded-xl shadow-sm border border-gray-200 overflow-hidden hover:shadow-md transition-shadow focus-visible:outline-2 focus-visible:outline-blue-500"
            >
              <div class="p-5 h-full flex flex-col">
                <div class="flex flex-wrap justify-between items-center gap-2 mb-3">
                  <el-tag
                    :type="item.entity_type === 'forum' ? 'success' : 'primary'"
                    size="small"
                  >
                    {{ {forum:'论坛',post:'贴文',message:'消息'}[item.entity_type] || '文章' }}
                  </el-tag>
                  <time :datetime="item.last_edit_at" class="text-xs text-gray-500">
                    {{ item.entity_type === 'message' ? '发送于' : item.entity_type === 'post' ? '时间' : '编辑于' }} {{ formatLatestEditAt(item.last_edit_at) }}
                  </time>
                </div>
                <h3 class="font-bold text-gray-900 text-lg mb-2 line-clamp-2 break-words" :title="item.title || '无标题'">
                  {{ item.title || item.clean_content?.slice(0, 40) || '无标题' }}
                </h3>
                <p class="text-gray-600 text-sm mb-4 line-clamp-3 break-words">
                  {{ item.clean_content || '暂无正文摘要' }}
                </p>
                <div class="flex items-center justify-between gap-3 mt-auto">
                  <div class="flex items-center space-x-2 min-w-0">
                    <div class="w-6 h-6 shrink-0 bg-blue-100 rounded-full flex items-center justify-center">
                      <Icon icon="mdi:source-repository" class="text-xs text-blue-600" />
                    </div>
                    <span class="text-xs text-gray-500 truncate" :title="[item.platform, item.section].filter(Boolean).join(' · ')">
                      {{ item.platform || '未知平台' }}
                    </span>
                  </div>
                  <div v-if="item.is_highlighted" class="flex items-center space-x-1 text-amber-500 shrink-0">
                    <Icon icon="mdi:star" />
                    <span class="text-xs font-medium">重点目标</span>
                  </div>
                </div>
              </div>
            </router-link>
          </div>
        </div>

        <!-- 情报分类统计表格 -->
        <div
          class="bg-white rounded-xl shadow-sm border border-gray-200 overflow-hidden"
        >
          <div class="p-5">
            <div class="flex items-center justify-between mb-4">
              <h3 class="font-bold text-gray-900">情报分类统计</h3>
              <el-radio-group v-model="statsTimeRange" size="small">
                <el-radio-button label="week">本周</el-radio-button>
                <el-radio-button label="month">本月</el-radio-button>
                <el-radio-button label="year">本年</el-radio-button>
              </el-radio-group>
            </div>

            <div class="overflow-x-auto">
              <table class="w-full">
                <thead>
                  <tr class="border-b border-gray-200">
                    <th class="text-left py-3 px-4 text-sm font-medium text-gray-500">分类</th>
                    <th class="text-left py-3 px-4 text-sm font-medium text-gray-500">数量</th>
                    <th class="text-left py-3 px-4 text-sm font-medium text-gray-500">占比</th>
                    <th class="text-left py-3 px-4 text-sm font-medium text-gray-500">变化趋势</th>
                    <th class="text-left py-3 px-4 text-sm font-medium text-gray-500">处理状态</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="stat in intelligenceStats" :key="stat.category" class="border-b border-gray-100 hover:bg-gray-50">
                    <td class="py-3 px-4">
                      <div class="flex items-center">
                        <div :class="['w-2 h-2 rounded-full mr-2', stat.colorClass]"></div>
                        <span class="font-medium">{{ stat.category }}</span>
                      </div>
                    </td>
                    <td class="py-3 px-4">{{ stat.count }}</td>
                    <td class="py-3 px-4">{{ stat.percentage }}</td>
                    <td class="py-3 px-4">
                      <div :class="['flex items-center', stat.trendClass]">
                        <Icon :icon="stat.trendIcon" />
                        <span class="ml-1">{{ stat.trend }}</span>
                      </div>
                    </td>
                    <td class="py-3 px-4">
                      <span :class="['px-2 py-1 text-xs font-medium rounded-full', getStatusClass(stat.statusType)]">
                        {{ stat.status }}
                      </span>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </div>
    </section>
    </template>
  </div>
</template>

<script setup>
import { ref, computed, watch, onActivated, onDeactivated, onBeforeUnmount, nextTick, markRaw } from "vue";
import { Icon } from "@iconify/vue";
import * as echarts from "echarts";
import Header from "@/components/Header.vue";
import { overviewApi } from "@/api/overview";
import { entityDetailPath } from '@/components/target/targetContent'
import { safeMode } from '@/stores/safeMode'
import { hasAll } from '@/utils/permissionKit'
import { PERM } from '@/utils/permissions'
import MobileWorkbench from '@/components/mobile/MobileWorkbench.vue';
import { useMobileViewport } from '@/composables/useMobileViewport';

defineOptions({ name: "Home" });
const { isMobile } = useMobileViewport();
const homeActive = ref(false);
const canOpenMessages = computed(() => hasAll([PERM.pages.search.access, PERM.operations.search.entity.execute, PERM.operations.content.message.read]))
let overviewVersion = 0

const RANGE_CONFIG = {
  trend30d: { n: 30, unit: "day" },
  trend90d: { n: 90, unit: "day" },
  trend1y: { n: 12, unit: "month" }
};

const PIE_COLORS = [
  "#3b82f6",
  "#06b6d4",
  "#10b981",
  "#f59e0b",
  "#8b5cf6",
  "#ec4899",
  "#14b8a6",
  "#f97316",
  "#6366f1",
  "#84cc16",
  "#64748b",
  "#0ea5e9"
];

const currentRange = ref("trend30d");
const statsTimeRange = ref("week");

const intelligenceStats = ref([
  { category: "网络安全", count: "3,842", percentage: "24%", trend: "+8.2%", status: "已分析", colorClass: "bg-blue-500", trendClass: "text-green-600", trendIcon: "mdi:trending-up", statusType: "primary" },
  { category: "市场动态", count: "2,956", percentage: "18%", trend: "+5.7%", status: "处理中", colorClass: "bg-green-500", trendClass: "text-green-600", trendIcon: "mdi:trending-up", statusType: "success" },
  { category: "政策法规", count: "1,874", percentage: "12%", trend: "-1.3%", status: "已归档", colorClass: "bg-purple-500", trendClass: "text-gray-600", trendIcon: "mdi:minus", statusType: "" },
  { category: "技术发展", count: "2,431", percentage: "15%", trend: "+12.4%", status: "待审核", colorClass: "bg-amber-500", trendClass: "text-green-600", trendIcon: "mdi:trending-up", statusType: "warning" }
]);

const overviewSummaryLoading = ref(false);
const overviewTrendLoading = ref(false);
const overviewPlatformLoading = ref(false);
let trendFetchGeneration = 0;
const trendChangeDisplay = ref("—");
const trendDailyDisplay = ref("—");
const trendChangeRateRaw = ref(null);
const platformSourceCount = ref(0);
const platformDistribution = ref([]);

const ALARM_PLACEHOLDER = 47;

const dataSummary = ref({
  total: 0,
  todayNew: 0,
  todayCrawl: 0,
  alarm: ALARM_PLACEHOLDER,
  lastUpdate: "—"
});

function formatSummaryNumber(v) {
  if (v == null || Number.isNaN(Number(v))) return "—";
  return Number(v).toLocaleString();
}

function formatLatestEditAt(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  const h = String(d.getHours()).padStart(2, "0");
  const min = String(d.getMinutes()).padStart(2, "0");
  const s = String(d.getSeconds()).padStart(2, "0");
  return `${y}-${m}-${day} ${h}:${min}:${s}`;
}

async function fetchSummaryStatus() {
  const version = overviewVersion
  overviewSummaryLoading.value = true;
  try {
    const res = await overviewApi.getSummaryStatus();
    if (version !== overviewVersion) return
    const d = res?.data;
    if (!d) {
      dataSummary.value = {
        total: 0,
        todayNew: 0,
        todayCrawl: 0,
        alarm: ALARM_PLACEHOLDER,
        lastUpdate: "—"
      };
      return;
    }
    dataSummary.value = {
      total: d.total_doc_count ?? 0,
      messages: d.message_count ?? 0,
      channels: d.channel_count ?? 0,
      groups: d.group_count ?? 0,
      todayNew: d.today_new_count ?? 0,
      todayCrawl: d.today_crawl_count ?? 0,
      alarm: ALARM_PLACEHOLDER,
      lastUpdate: formatLatestEditAt(d.latest_last_edit_at)
    };
  } catch {
    dataSummary.value = {
      total: 0,
      todayNew: 0,
      todayCrawl: 0,
      alarm: ALARM_PLACEHOLDER,
      lastUpdate: "—"
    };
  } finally {
    overviewSummaryLoading.value = false;
  }
}

const latestIntelligence = ref([]);
const latestIntelligenceLoading = ref(false);
const latestIntelligenceError = ref(false);
let latestIntelligenceTimer = null;

/** 加载按内容最后编辑时间倒序排列的最新情报，供自动刷新和手动重试使用。 */
async function fetchLatestIntelligence() {
  if (latestIntelligenceLoading.value) return;
  const version = overviewVersion
  latestIntelligenceLoading.value = true;
  latestIntelligenceError.value = false;
  try {
    const res = await overviewApi.getLatestIntelligence({ limit: 3 });
    if (!Array.isArray(res?.data?.items)) throw new Error("最新情报响应格式错误");
    if (version === overviewVersion) {
      latestIntelligence.value = res.data.items.filter(item => item.entity_type !== 'message' || entityDetailPath(item))
    }
  } catch {
    latestIntelligence.value = [];
    latestIntelligenceError.value = true;
  } finally {
    latestIntelligenceLoading.value = false;
  }
}

const metrics = ref({
  report: { count: 312, percent: 78, trend: "+5.2%", color: "#3b82f6" },
  security: { score: 94, percent: 94, status: "稳定", color: "#10b981" },
  speed: { time: 2.3, percent: 65, status: "需优化", color: "#f59e0b" }
});

const trendChart = ref(null);
const sourceChart = ref(null);
const reportChart = ref(null);
const securityChart = ref(null);
const speedChart = ref(null);

const trendChangeRateClass = computed(() => {
  const v = trendChangeRateRaw.value;
  if (v == null) return "text-gray-500";
  if (v > 0) return "text-green-600";
  if (v < 0) return "text-red-600";
  return "text-gray-900";
});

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

async function fetchNewDataStatus() {
  const rangeKey = currentRange.value;
  const cfg = RANGE_CONFIG[rangeKey];
  if (!cfg) return;
  const myGen = ++trendFetchGeneration;
  overviewTrendLoading.value = true;
  try {
    const res = await overviewApi.getNewDataStatus({ n: cfg.n, unit: cfg.unit });
    if (myGen !== trendFetchGeneration) return;
    if (currentRange.value !== rangeKey) return;
    const data = res?.data;
    if (!data) {
      trendChangeDisplay.value = "—";
      trendDailyDisplay.value = "—";
      trendChangeRateRaw.value = null;
      applyTrendChartOption([], [], cfg.unit);
      return;
    }
    const buckets = Array.isArray(data.buckets) ? data.buckets : [];
    const labels = buckets.map((b) => formatBucketLabel(b.period_start, data.unit || cfg.unit));
    const values = buckets.map((b) => Number(b.doc_count) || 0);
    trendChangeRateRaw.value =
      data.change_rate_percent == null ? null : Number(data.change_rate_percent);
    trendChangeDisplay.value = formatChangeRatePercent(data.change_rate_percent);
    const avg = data.average_daily;
    trendDailyDisplay.value =
      avg == null ? "—" : `${Number(avg).toLocaleString()}条`;
    applyTrendChartOption(labels, values, data.unit || cfg.unit);
  } catch {
    if (myGen !== trendFetchGeneration) return;
    if (currentRange.value !== rangeKey) return;
    trendChangeDisplay.value = "—";
    trendDailyDisplay.value = "—";
    trendChangeRateRaw.value = null;
    applyTrendChartOption([], [], cfg.unit);
  } finally {
    if (myGen === trendFetchGeneration) overviewTrendLoading.value = false;
  }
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

async function fetchPlatformStatus() {
  overviewPlatformLoading.value = true;
  try {
    const res = await overviewApi.getPlatformStatus();
    const data = res?.data;
    const rows = Array.isArray(data?.by_platform) ? data.by_platform : [];
    platformDistribution.value = rows.map((r, i) => ({
      name: r.platform ?? "",
      value: Number(r.doc_count) || 0,
      color: PIE_COLORS[i % PIE_COLORS.length]
    }));
    platformSourceCount.value = rows.length;
    applySourceChartOption();
  } catch {
    platformDistribution.value = [];
    platformSourceCount.value = 0;
    applySourceChartOption();
  } finally {
    overviewPlatformLoading.value = false;
  }
}

function applySourceChartOption() {
  if (!sourceChart.value) return;
  const data = platformDistribution.value;
  const hasData = data.some((d) => d.value > 0);
  const option = {
    tooltip: {
      trigger: "item",
      formatter: (p) => {
        const n = p?.name ?? "";
        const c = p?.value ?? 0;
        const pct = p?.percent != null ? p.percent.toFixed(1) : "0";
        return `${n}<br/>文档数: ${Number(c).toLocaleString()} (${pct}%)`;
      }
    },
    legend: {
      orient: "vertical",
      left: "60%",
      top: "center",
      textStyle: { color: "#6b7280", fontSize: 12 },
      itemGap: 15,
      formatter: (name) => {
        const item = data.find((d) => d.name === name);
        if (!item) return name;
        return `${name}: ${Number(item.value).toLocaleString()}`;
      }
    },
    series: [
      {
        name: "情报来源分布",
        type: "pie",
        radius: ["40%", "70%"],
        center: ["30%", "50%"],
        avoidLabelOverlap: false,
        itemStyle: { borderRadius: 8, borderColor: "#fff", borderWidth: 2 },
        label: { show: false },
        emphasis: { label: { show: true, fontSize: 14, fontWeight: "bold" } },
        labelLine: { show: false },
        data: hasData
          ? data.map((item) => ({
              name: item.name,
              value: item.value,
              itemStyle: { color: item.color }
            }))
          : []
      }
    ]
  };
  if (!hasData) {
    option.graphic = [
      {
        type: "text",
        left: "center",
        top: "middle",
        style: { text: "暂无分布数据", fill: "#9ca3af", fontSize: 14 }
      }
    ];
  } else {
    option.graphic = [];
  }
  sourceChart.value.setOption(option, true);
}

function getStatusClass(type) {
      const statusMap = {
        primary: 'bg-blue-100 text-blue-700',
        success: 'bg-green-100 text-green-700',
        warning: 'bg-amber-100 text-amber-700',
        '': 'bg-purple-100 text-purple-700'
      }
      return statusMap[type] || 'bg-gray-100 text-gray-700'
    }

function onTrendRangeChange() {
  fetchNewDataStatus();
}

function setMetricsCharts() {
      const m = metrics.value;

      if (reportChart.value) {
        reportChart.value.setOption({ grid: { left: 0, right: 0, top: 0, bottom: 0 }, xAxis: { show: false }, yAxis: { show: false }, series: [{ type: "bar", data: [m.report.percent], barWidth: "100%", itemStyle: { color: m.report.color, borderRadius: 4 }, label: { show: false } }] });
      }

      if (securityChart.value) {
        securityChart.value.setOption({ grid: { left: 0, right: 0, top: 0, bottom: 0 }, xAxis: { show: false }, yAxis: { show: false }, series: [{ type: "bar", data: [m.security.percent], barWidth: "100%", itemStyle: { color: m.security.color, borderRadius: 4 }, label: { show: false } }] });
      }

      if (speedChart.value) {
        speedChart.value.setOption({ grid: { left: 0, right: 0, top: 0, bottom: 0 }, xAxis: { show: false }, yAxis: { show: false }, series: [{ type: "bar", data: [m.speed.percent], barWidth: "100%", itemStyle: { color: m.speed.color, borderRadius: 4 }, label: { show: false } }] });
      }
    }

let resizeHandler = null;

function initCharts() {
  nextTick(() => {
    if (!homeActive.value || isMobile.value || trendChart.value) return;
    const trendEl = document.getElementById("trend-chart");
    const sourceEl = document.getElementById("source-chart");
    if (trendEl) trendChart.value = markRaw(echarts.init(trendEl));
    if (sourceEl) sourceChart.value = markRaw(echarts.init(sourceEl));
    const reportEl = document.getElementById("report-chart");
    if (reportEl) reportChart.value = markRaw(echarts.init(reportEl));
    const securityEl = document.getElementById("security-chart");
    if (securityEl) securityChart.value = markRaw(echarts.init(securityEl));
    const speedEl = document.getElementById("speed-chart");
    if (speedEl) speedChart.value = markRaw(echarts.init(speedEl));

    applyTrendChartOption([], [], "day");
    applySourceChartOption();
    setMetricsCharts();

    Promise.all([fetchNewDataStatus(), fetchPlatformStatus()]).catch(() => {});

    resizeHandler = () => {
      trendChart.value?.resize();
      sourceChart.value?.resize();
      reportChart.value?.resize();
      securityChart.value?.resize();
      speedChart.value?.resize();
    };
    window.addEventListener("resize", resizeHandler);
  });
}

/** """进入桌面概览时恢复图表与最新情报刷新。""" */
function startDesktopOverview() {
  if (!homeActive.value || isMobile.value) return;
  fetchSummaryStatus();
  initCharts();
  fetchLatestIntelligence();
  window.clearInterval(latestIntelligenceTimer);
  latestIntelligenceTimer = window.setInterval(() => {
    if (document.visibilityState === "visible") fetchLatestIntelligence();
  }, 60000);
}

/** """释放桌面图表，避免手机分支或缓存页面继续轮询。""" */
function stopDesktopOverview() {
  ++overviewVersion
  latestIntelligenceLoading.value = false
  latestIntelligence.value = []
  dataSummary.value = { ...dataSummary.value, messages: 0, groups: 0, channels: 0 }
  window.clearInterval(latestIntelligenceTimer);
  if (resizeHandler) window.removeEventListener("resize", resizeHandler);
  resizeHandler = null;
  for (const chart of [trendChart, sourceChart, reportChart, securityChart, speedChart]) {
    chart.value?.dispose();
    chart.value = null;
  }
}

watch([isMobile, safeMode, canOpenMessages], () => {
  stopDesktopOverview();
  startDesktopOverview();
});
onActivated(() => {
  homeActive.value = true;
  startDesktopOverview();
});
onDeactivated(() => {
  homeActive.value = false;
  stopDesktopOverview();
});
onBeforeUnmount(() => {
  homeActive.value = false;
  stopDesktopOverview();
});
</script>
