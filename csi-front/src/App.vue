<template>
  <div :class="{ 'mobile-app': mobileShell, 'mobile-keyboard-open': keyboardOpen }">
    <MobileNavigation v-if="mobileShell && !['message-detail', 'message-reference'].includes(route.name)" />
    <router-view v-slot="{ Component }">
      <keep-alive :key="cacheIdentity" :include="cachedViewNames">
        <component :is="Component" :key="contentKey" />
      </keep-alive>
    </router-view>
  </div>
  <Teleport to="body">
    <div v-if="safeMode" class="safe-mode-watermark" role="status">安全模式</div>
  </Teleport>
</template>

<script setup>
import { computed, nextTick, watch, watchEffect } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { getAuthState } from '@/stores/auth'
import { safeMode } from '@/stores/safeMode'
import { rememberRecentVisit } from '@/stores/recentVisits'
import { useMobileViewport } from '@/composables/useMobileViewport'
import MobileNavigation from '@/components/mobile/MobileNavigation.vue'

defineOptions({ name: 'App' })

const router = useRouter()
const route = useRoute()
const { isMobile, keyboardOpen, viewportHeight, viewportTop, keyboardOffset } = useMobileViewport()
const mobileShell = computed(() => isMobile.value && Boolean(getAuthState().accessToken) && route.name !== 'login')
const cacheIdentity = computed(() => getAuthState().sessionId || getAuthState().accessToken || 'anonymous')
// 区分两种模式的内容缓存，避免切换时卸载其他页面的编辑草稿。
const contentViews = new Set(['home', 'platform', 'platform-list', 'target-management', 'highlight-target-list',
  'article-detail', 'forum-detail', 'post-detail', 'message-detail', 'message-reference'])
const contentKey = computed(() => contentViews.has(route.name) ? `${route.name}:${safeMode.value}` : undefined)

watch(() => [route.fullPath, cacheIdentity.value], () => rememberRecentVisit(route), { immediate: true })

watchEffect(() => {
  const style = document.documentElement.style
  style.setProperty('--mobile-viewport-height', `${viewportHeight.value}px`)
  style.setProperty('--mobile-viewport-top', `${viewportTop.value}px`)
  style.setProperty('--mobile-keyboard-offset', `${keyboardOffset.value}px`)
})

watch([keyboardOpen, viewportHeight], async ([open]) => {
  if (!open) return
  await nextTick()
  // 等弹层适应键盘高度后，将正在编辑的字段滚动到可见区域。
  document.activeElement?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
})
const cachedViewNames = computed(() => {
  return router.getRoutes()
    .filter(r => r.meta?.keepAlive)
    .map(r => {
      if (r.meta?.cacheName) return r.meta.cacheName
      const comp = r.components?.default ?? r.component
      return comp?.name
    })
    .filter(Boolean)
})
</script>

<style>
.safe-mode-watermark {
  position: fixed;
  z-index: 2147483647;
  right: max(32px, env(safe-area-inset-right));
  bottom: calc(28px + env(safe-area-inset-bottom));
  pointer-events: none;
  user-select: none;
  color: #475569;
  text-shadow: 0 0 3px #fff, 0 1px 1px #fff;
  opacity: .42;
  font-size: 26px;
  font-weight: 500;
  letter-spacing: .08em;
  line-height: 1.3;
}
@media (max-width: 767px) {
  .safe-mode-watermark {
    right: max(14px, env(safe-area-inset-right));
    bottom: calc(78px + env(safe-area-inset-bottom));
    font-size: 18px;
  }
  .el-message-box.touch-confirm { border-radius: 18px; padding: 18px; overflow-wrap: anywhere; }
  .touch-confirm .el-message-box__btns { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 12px; }
  .touch-confirm .el-message-box__btns .el-button { min-height: 46px; margin: 0; border-radius: 10px; }
  .touch-confirm .el-message-box__headerbtn { width: 44px; height: 44px; }
}
</style>
