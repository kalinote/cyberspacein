<template>
  <div class="studio">
    <Header />
    <FunctionalPageHeader v-if="route.params.section === 'targets' && !isMobile"
      title-prefix="情报" title-suffix="目标" subtitle="管理跟踪目标与关系图谱，配置匹配规则，审核新线索。"
      :back-handler="() => router.push('/target')" />
    <main>
      <div v-if="route.params.section !== 'targets' || isMobile" class="line heading"><h1>{{ sections[route.params.section] }}</h1><span class="hint">共享工作区</span></div>
      <nav class="studio-nav">
        <router-link v-for="(label, section) in sections" :key="section" :to="'/studio/' + section">{{ label }}</router-link>
      </nav>
      <Targets v-if="route.params.section === 'targets'" />
      <Lab v-else-if="route.params.section === 'components'" />
      <Metrics v-else :key="route.params.section" :resources="route.params.section === 'resources'" />
    </main>
  </div>
</template>

<script setup>
import FunctionalPageHeader from '@/components/page-header/FunctionalPageHeader.vue'
import { useMobileViewport } from '@/composables/useMobileViewport'
import { useRoute, useRouter } from 'vue-router'
import Header from '@/components/Header.vue'
import Targets from './Targets.vue'
import Lab from './Lab.vue'
import Metrics from './Metrics.vue'
const route = useRoute()
const router = useRouter()
const { isMobile } = useMobileViewport()
const sections = { targets: '情报目标', metrics: '分析统计', resources: '系统资源', components: '组件运行' }
</script>

<style>
.studio { min-height:100dvh; background:#f5f7fb; color:#182c46; font-size:14px }
.studio main { max-width:1320px; margin:auto; padding:24px 32px 64px }
.studio main h1 { font-size:26px; font-weight:750; letter-spacing:.01em }
.studio main h2,.studio .sheet h2 { font-size:18px; font-weight:700 }
.studio .line,.studio .tools,.studio-nav { display:flex; align-items:center; gap:12px; flex-wrap:wrap }
.studio .line { justify-content:space-between }
.studio .tools { gap:8px }
.studio .tools .el-button+.el-button { margin:0 }
.studio .hint,.studio small { color:#60738c; font-size:13px; line-height:1.65 }
.studio-nav { margin:15px 0 22px; border-bottom:1px solid #dce4ef; gap:24px }
.studio-nav a { color:#556780; padding:12px 2px; border-bottom:3px solid transparent; font-weight:600 }
.studio-nav .router-link-active { color:#1d57b5; border-color:#2563eb }
.studio .panel,.studio .kpis>div { padding:20px; border:1px solid #dfe7f0; border-radius:14px; background:white; min-width:0; overflow-wrap:anywhere }
.studio .panel+.panel { margin-top:14px }
.studio .split { display:grid; grid-template-columns:minmax(270px, .85fr) minmax(0,2fr); gap:18px; align-items:start }
.studio .split>.panel { margin:0 }
.studio .kpis { display:grid; gap:12px; grid-template-columns:repeat(auto-fit,minmax(140px,1fr)); margin:14px 0 }
.studio .kpis strong { display:block; font-size:23px; font-weight:700; font-variant-numeric:tabular-nums; color:#163969 }
.studio .item { padding:14px 0; border-bottom:1px solid #edf1f5; overflow-wrap:anywhere }
.studio .pick { display:block; text-align:left; width:100%; cursor:pointer; padding:13px 12px; margin-top:5px; border-radius:9px; overflow-wrap:anywhere }
.studio .pick:hover,.studio .pick.chosen { color:#174da5; background:#edf4ff }
.studio .pick small { display:block; margin-top:4px }
.studio .stack { display:grid; gap:14px; min-width:0 }
.studio .stack>label,.studio .pair label { display:grid; gap:6px; font-weight:500; min-width:0 }
.studio .pair { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px }
.studio .tools>.el-select { width:155px }
.studio .tools>.el-input { width:180px; flex-grow:1 }
.studio main a:not(.studio-nav a) { color:#225cbb; font-weight:550 }
.studio .scroll { overflow:auto; max-height:58vh }
.studio pre { white-space:pre-wrap; overflow-wrap:anywhere; max-height:320px; overflow:auto; font-size:13px; padding:14px; background:#12243c; color:#dfefff; border-radius:9px }
.studio .sheet .el-drawer__header { margin-bottom:4px; font-weight:700; color:#183556 }
.studio .sheet .el-drawer__footer { border-top:1px solid #e0e7ef; padding-bottom:max(14px,env(safe-area-inset-bottom)) }
.studio .track { height:6px; background:#e6eef9; border-radius:3px; overflow:hidden; margin:6px 0 }
.studio .track i { display:block; height:100%; background:#3478d9 }
@media(max-width:767px){
  .mobile-app .studio .heading { display:none }
  .studio main { min-width:0; overflow-wrap:anywhere }
  .studio .stack { grid-template-columns:minmax(0,1fr) }
  .studio .stack>*,.studio .pair>*,.studio .line>*,.studio .tools>* { min-width:0; max-width:100% }
  .studio .pair>.el-button { margin:0 }
  .studio .sheet.el-drawer { top:var(--mobile-viewport-top,0); height:var(--mobile-viewport-height,100dvh); }
  .studio .sheet .el-drawer__body { overscroll-behavior:contain }
  .studio .sheet .el-drawer__close-btn,.studio .sheet .el-button,.studio .el-checkbox,.studio summary,.studio .el-button.is-link { min-height:44px }
  .studio .sheet .el-drawer__close-btn { min-width:44px }
  .studio summary { cursor:pointer; padding:10px 0 }
  .studio input,.studio textarea { font-size:16px; max-width:100% }
  .studio .sheet .el-checkbox { margin-right:12px }
  .studio .process-row { text-align:left; border-top:1px solid #e1eaf6; padding-top:12px; }
  .studio .process-row b { overflow:hidden; white-space:nowrap; text-overflow:ellipsis; flex:1 }
  .studio .process-row .line+.line { color:#426183; margin-top:8px; font-variant-numeric:tabular-nums }
  .studio .phone-switch { display:flex; gap:4px; background:#edf3fb; border-radius:12px; padding:4px }
  .studio .phone-switch button { flex:1; min-height:44px; border-radius:9px; font-weight:600; color:#526880 }
  .studio .phone-switch [aria-pressed=true] { background:#fff; color:#195aba; box-shadow:0 1px 4px #244f8420 }
  .phone-field { display:block; width:100%; min-width:0; min-height:46px; margin-top:5px; padding:8px; background:#f3f6fc; border-radius:10px; color:#18395e; font-size:16px }
  .studio .target-totals { grid-template-columns:repeat(4,minmax(0,1fr)); gap:0; border-radius:12px; background:white; padding:10px 0 }
  .studio .target-totals>div { padding:0; text-align:center; border:0; border-radius:0 }
  .studio .target-totals small { font-size:12px; white-space:nowrap }
  .studio .sheet .stack>label.el-checkbox { display:inline-flex; align-items:center }
  .studio .sheet .stack>label { grid-template-columns:minmax(0,1fr) }
  .studio .sheet .el-drawer__footer .tools { justify-content:space-between }
  .studio .sheet .el-drawer__footer .tools .el-button { flex:1 }
  .studio .sheet .el-input-number { width:100% }
  .studio .sheet .el-button { min-width:44px }
  .studio .target-totals strong { font-size:19px }
  .studio .phone-tabs { display:grid; grid-template-columns:repeat(3,1fr); margin:12px 0; gap:6px }
  .studio .phone-tabs button { min-height:44px; background:white; border:1px solid #dce6f4; border-radius:10px; color:#416185 }
  .studio .phone-tabs [aria-pressed=true] { color:#174fb7; background:#e7f0ff; border-color:#aac8ff; font-weight:600 }
  .studio .phone-tabs button.create { background:#2364ce; color:white; border-color:#2364ce }

  .studio main { padding:14px 12px 100px }
  .studio main h1 { font-size:22px }
  .studio-nav { position:fixed; bottom:0; left:0; right:0; margin:0; padding:0 4px env(safe-area-inset-bottom); background:white; border-top:1px solid #dbe5f2; z-index:10; justify-content:space-around; gap:0 }
  .mobile-app .studio-nav { position:sticky; top:var(--mobile-header-height); border-radius:12px; margin-bottom:12px; padding:0 }
  .studio-nav a { font-size:13px; padding:16px 4px; border-top:3px solid transparent; border-bottom:none }
  .studio .heading { margin-bottom:14px }
  .studio .split { display:block }
  .studio .split>.panel+.panel { margin-top:12px }
  .studio .panel,.studio .kpis:not(.target-totals)>div { padding:14px }
  .studio .kpis:not(.target-totals) { grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px }
  .studio .tools>.el-select { width:calc(50% - 5px); flex-grow:1 }
  .studio main .el-button:not(.is-link),.studio .el-input__wrapper,.studio .el-select__wrapper { min-height:44px }
  .studio .el-tabs__item { height:46px }
  .studio .scroll { max-height:none }
  .studio .sheet .el-drawer__body { padding:14px 14px 24px }
  .studio .sheet .el-input-number__decrease,.studio .sheet .el-input-number__increase { width:44px; line-height:42px }
  .studio .sheet .el-input-number .el-input__wrapper { padding-inline:46px }
  .studio .sheet .el-input-number { height:44px }
  .studio .sheet .el-drawer__footer { padding-inline:14px }
  .studio-nav a { min-height:44px }
}
@media (max-width:767px) and (max-height:480px) {
  .mobile-app .studio-nav { position:static }
  .studio .sheet .el-drawer__header { padding-top:4px }
  .studio .sheet .el-drawer__footer { padding-block:6px max(6px,env(safe-area-inset-bottom)) }
}
</style>
