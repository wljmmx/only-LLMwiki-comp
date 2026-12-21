<script setup lang="ts">
import { ref, onMounted } from 'vue'
import {
  NCard, NButton, NSpace, NStatistic, NGrid, NGi, NTag, NSpin,
  NDataTable, NAlert, useMessage, type DataTableColumns,
} from 'naive-ui'
import { getAuthToken } from '@/api/index'
import PageHeader from '@/components/common/PageHeader.vue'

const message = useMessage()
const loading = ref(false)
const warming = ref(false)
const warmupResult = ref<any>(null)
const cost = ref<any>(null)
const costCols: DataTableColumns = [
  { title: '后端', key: 'backend', width: 120 },
  { title: '调用数', key: 'calls', width: 100 },
  { title: 'Token', key: 'tokens', width: 120 },
  { title: '费用($)', key: 'cost' },
]

async function warmup() {
  warming.value = true
  warmupResult.value = null
  try {
    const token = getAuthToken()
    const resp = await fetch('/api/v1/aiops/ai/warmup', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: '{}',
    })
    if (resp.ok) {
      warmupResult.value = await resp.json()
      if (warmupResult.value.warmup?.success) {
        message.success(`预热成功：${warmupResult.value.warmup.backend} · ${warmupResult.value.warmup.model}`)
      } else {
        message.error(`预热失败：${warmupResult.value.warmup?.error || '未知'}`)
      }
    }
  } catch {
    message.error('预热请求失败')
  } finally {
    warming.value = false
  }
}

async function loadCost() {
  loading.value = true
  try {
    const token = getAuthToken()
    const resp = await fetch('/api/v1/aiops/ai/cost', {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    if (resp.ok) cost.value = await resp.json()
  } catch { /* silent */ } finally {
    loading.value = false
  }
}

onMounted(() => {
  loadCost()
})
</script>

<template>
  <div class="aiops-tuning-view">
    <PageHeader title="AI 能力调优" subtitle="模型预热/连通测试/embedding 检查/成本监控" />

    <n-space vertical size="medium">
      <n-card title="模型预热" size="small">
        <n-space vertical>
          <n-space justify="space-between" align="center">
            <n-button type="primary" :loading="warming" @click="warmup">
              一键预热 LLM 模型
            </n-button>
            <span style="font-size: 12px; color: var(--n-text-color-3)">
              预热加载模型到内存，避免首次调用冷启动延迟
            </span>
          </n-space>
          <n-alert v-if="warmupResult" :type="warmupResult.warmup?.success ? 'success' : 'error'" :bordered="false">
            <template v-if="warmupResult.warmup?.success">
              预热成功：{{ warmupResult.warmup.backend }} · {{ warmupResult.warmup.model }}
            </template>
            <template v-else>
              预热失败：{{ warmupResult.warmup?.error || '未知错误' }}
            </template>
            <br />
            Embedding：
            <n-tag :type="warmupResult.embedding?.available ? 'success' : 'warning'" size="small">
              {{ warmupResult.embedding?.available ? '可用' : warmupResult.embedding?.note || '不可用' }}
            </n-tag>
          </n-alert>
        </n-space>
      </n-card>

      <n-card title="AI 成本统计" size="small">
        <n-spin :show="loading">
          <n-grid :cols="3" :x-gap="16">
            <n-gi>
              <n-statistic label="总调用数" :value="cost?.total_calls || 0" />
            </n-gi>
            <n-gi>
              <n-statistic label="总 Token" :value="cost?.total_tokens || 0" />
            </n-gi>
            <n-gi>
              <n-statistic label="总成本($)" :value="cost?.total_cost || 0" />
            </n-gi>
          </n-grid>
          <n-data-table
            v-if="cost?.by_backend?.length"
            :columns="costCols"
            :data="cost.by_backend"
            :bordered="false"
            size="small"
            style="margin-top: 12px"
          />
        </n-spin>
      </n-card>
    </n-space>
  </div>
</template>

<style scoped>
.aiops-tuning-view {
  padding: 16px;
}
</style>
