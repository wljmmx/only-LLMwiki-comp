<script setup lang="ts">
import {
  NConfigProvider,
  NMessageProvider,
  NDialogProvider,
  NLoadingBarProvider,
  darkTheme,
  zhCN,
  dateZhCN,
  enUS,
  dateEnUS,
  type GlobalThemeOverrides,
} from 'naive-ui'
import { computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { useAppStore } from '@/stores/app'
import ErrorBoundary from '@/components/common/ErrorBoundary.vue'
import LoadingBarBridge from '@/components/common/LoadingBarBridge'
import PageSkeleton from '@/components/common/PageSkeleton.vue'

const appStore = useAppStore()
const { locale } = useI18n()
const theme = computed(() => (appStore.darkMode ? darkTheme : null))

// P0-2a: Naive UI locale 响应 i18n 语言切换
const naiveLocale = computed(() => (locale.value === 'en-US' ? enUS : zhCN))
const naiveDateLocale = computed(() => (locale.value === 'en-US' ? dateEnUS : dateZhCN))

// P0-2: Naive UI 主题覆盖，对齐品牌令牌（现代化：响应暗色模式）
const themeOverrides = computed<GlobalThemeOverrides>(() => {
  const isDark = appStore.darkMode
  return {
    common: {
      primaryColor: isDark ? '#4098fc' : '#2080f0',
      primaryColorHover: isDark ? '#5ba8ff' : '#4098fc',
      primaryColorPressed: isDark ? '#1a6fd4' : '#1060d4',
      primaryColorSuppl: isDark ? '#4098fc' : '#2080f0',
      successColor: isDark ? '#36b76d' : '#18a058',
      warningColor: isDark ? '#f5b54d' : '#f0a020',
      errorColor: isDark ? '#e54871' : '#d03050',
      infoColor: isDark ? '#8ad8f0' : '#70c0e8',
      borderRadius: '10px',
      borderRadiusSmall: '6px',
      fontFamily:
        "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', sans-serif",
      fontSize: '14px',
    },
    Card: {
      borderRadius: '12px',
      boxShadow: isDark
        ? '0 1px 3px rgba(0,0,0,0.24), 0 1px 2px rgba(0,0,0,0.20)'
        : '0 1px 3px rgba(0,0,0,0.06), 0 1px 2px rgba(0,0,0,0.04)',
      paddingMedium: '20px',
      paddingSmall: '14px',
    },
    Menu: {
      borderRadius: '8px',
      itemColorActive: isDark ? 'rgba(64,152,252,0.15)' : 'rgba(32,128,240,0.10)',
      itemColorActiveHover: isDark ? 'rgba(64,152,252,0.20)' : 'rgba(32,128,240,0.14)',
    },
    Button: {
      fontWeight: '500',
      borderRadiusMedium: '10px',
      borderRadiusSmall: '6px',
    },
    Input: {
      borderRadius: '8px',
    },
    Tag: {
      borderRadius: '6px',
    },
    Table: {
      borderRadius: '10px',
      thColor: isDark ? '#26262a' : '#f9fafb',
      tdColor: isDark ? '#1f1f23' : '#ffffff',
    },
  }
})

onMounted(() => {
  // P0-3: 初始化响应式 + 绑定系统主题
  appStore.updateViewport()
  appStore.bindOsTheme()

  const onResize = () => appStore.updateViewport()
  window.addEventListener('resize', onResize)
})
</script>

<template>
  <NConfigProvider
    :theme="theme"
    :theme-overrides="themeOverrides"
    :locale="naiveLocale"
    :date-locale="naiveDateLocale"
  >
    <NLoadingBarProvider>
      <LoadingBarBridge />
      <NMessageProvider>
        <NDialogProvider>
          <ErrorBoundary>
            <router-view v-slot="{ Component }">
              <transition name="fade" mode="out-in">
                <Suspense>
                  <component :is="Component" />
                  <template #fallback>
                    <PageSkeleton />
                  </template>
                </Suspense>
              </transition>
            </router-view>
          </ErrorBoundary>
        </NDialogProvider>
      </NMessageProvider>
    </NLoadingBarProvider>
  </NConfigProvider>
</template>
