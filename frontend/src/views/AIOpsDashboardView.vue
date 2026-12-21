<script setup lang="ts">
import { ref, onMounted, h } from 'vue'
import {
  NCard, NButton, NSpace, NStatistic, NGrid, NGi, NTag, NSpin,
  NDataTable, NAlert, useMessage,
} from 'naive-ui'
import { getAuthToken } from '@/api/index'
import PageHeader from '@/components/common/PageHeader.vue'

const message = useMessage()
const loading = ref(false)
const correlating = ref(false)
const dashboard = ref<any>(null)
const correlateResult = ref<any>(null)

async function loadDashboard() {
  loading.value = true
  try {
    const token = getAuthToken()
    const resp = await fetch('/api/v1/aiops/dashboard', {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    if (resp.ok) dashboard.value = await resp.json()
  } catch { /* silent */ } finally {
    loading.value = false
  }
}

async function autoCorrelate() {
  correlating.value = true
  correlateResult.value = null
  try {
    const token = getAuthToken()
    const resp = await fetch('/api/v1/aiops/auto-correlate', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
    })
    if (resp.ok) {
      correlateResult.value = await resp.json()
      message.success(`自动关联完成：${correlateResult.value.incidents_created} 个 Incident`)
      await loadDashboard()
    } else {
      message.error('自动关联失败')
    }
  } catch {
    message.error('请求失败')
  } finally {
    correlating.value = false
  }
}

const statCards = ref<any[]>([])
const dashboardCols = [
  { title: 'Incident ID', key: 'incident_id', width: 180 },
  { title: '严重度', key: 'severity', width: 100 },
  { title: '范围', key: 'scope', ellipsis: { tooltip: true } },
  { title: 'Runbook 建议', key: 'runbook_hint', ellipsis: { tooltip: true } },
]

onMounted(() => {
  loadDashboard()
  // 响应式更新 statCards
  const update = () => {
    if (!dashboard.value) return
    const d = dashboard.value
    statCards.value = [
      { label: 'Incident（开放）', value: d.incidents?.open ?? 0, color: '#d03050' },
      { label: 'Incident（已关闭）', value: d.incidents?.closed ?? 0, color: '#909399' },
      { label: '图谱实体', value: d.graph?.entities ?? 0, color: '#2080f0' },
      { label: '图谱关系', value: d.graph?.relations ?? 0, color: '#18a058' },
    ]
  }
  update()
  // watch dashboard 变化
  const timer = setInterval(update, 3000)
  onUnmounted(() => clearInterval(timer))
})

import { onUnmounted } from 'vue'
</script>

<template>
  <div class="aiops-dashboard-view">
    <PageHeader title="监控告警台" subtitle="维护人员一屏掌握全局：Incident/告警/图谱/AI 状态" />

    <n-space vertical size="medium">
      <n-card size="small">
        <n-space justify="space-between" align="center">
          <n-space>
            <n-button type="primary" :loading="correlating" @click="autoCorrelate">
              一键自动关联
            </n-button>
            <n-button quaternary @click="loadDashboard">刷新</n-button>
          </n-space>
          <span style="font-size: 12px; color: var(--n-text-color-3)">
            自动关联：事件→Incident→Runbook→告警通知
          </span>
        </n-space>
      </n-card>

      <n-spin :show="loading">
        <n-grid :cols="4" :x-gap="16" :y-gap="16">
          <n-gi v-for="card in statCards" :key="card.label">
            <n-card>
              <n-statistic :label="card.label" :value="card.value">
                <template #prefix>
                  <span :style="{ color: card.color }">●</span>
                </template>
              </n-statistic>
            </n-card>
          </n-gi>
        </n-grid>
      </n-spin>

      <n-card v-if="dashboard?.ai_status" title="AI 状态" size="small">
        <n-space>
          <n-tag :type="dashboard.ai_status.available ? 'success' : 'error'">
            {{ dashboard.ai_status.backend }} · {{ dashboard.ai_status.model }}
          </n-tag>
          <n-tag type="info">可用：{{ dashboard.ai_status.available ? '是' : '否' }}</n-tag>
        </n-space>
      </n-card>

      <n-card v-if="correlateResult" title="自动关联结果" size="small">
        <n-alert :type="correlateResult.incidents_created > 0 ? 'success' : 'info'" :bordered="false">
          扫描事件 {{ correlateResult.events_scanned }} |
          生成 Incident {{ correlateResult.incidents_created }} |
          生成 Runbook {{ correlateResult.runbooks_generated }}
        </n-alert>
        <n-data-table
          v-if="correlateResult.details?.length"
          :columns="dashboardCols"
          :data="correlateResult.details"
          :bordered="false"
          size="small"
          style="margin-top: 12px"
        />
      </n-card>
    </n-space>
  </div>
</template>

<style scoped>
.aiops-dashboard-view {
  padding: 16px;
}
</style>
