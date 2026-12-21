<script setup lang="ts">
import { ref, onMounted } from 'vue'
import {
  NCard, NButton, NSpace, NStatistic, NGrid, NGi, NTag, NSpin,
  NDescriptions, NDescriptionsItem, NAlert, useMessage,
} from 'naive-ui'
import { getAuthToken } from '@/api/index'
import PageHeader from '@/components/common/PageHeader.vue'

const message = useMessage()
const loading = ref(false)
const warming = ref(false)
const availability = ref<any>(null)
const cost = ref<any>(null)

async function loadAvailability() {
  loading.value = true
  try {
    const token = getAuthToken()
    const resp = await fetch('/api/v1/aiops/ai-availability', {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    if (resp.ok) availability.value = await resp.json()
  } catch { /* silent */ } finally {
    loading.value = false
  }
}

async function loadCost() {
  try {
    const token = getAuthToken()
    const resp = await fetch('/api/v1/aiops/ai/cost', {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    if (resp.ok) cost.value = await resp.json()
  } catch { /* silent */ }
}

async function warmup() {
  warming.value = true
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
      const d = await resp.json()
      if (d.warmup?.success) {
        message.success(`预热成功：${d.warmup.backend} · ${d.warmup.model}`)
      } else {
        message.error(`预热失败：${d.warmup?.error || '未知错误'}`)
      }
      await loadAvailability()
    }
  } catch {
    message.error('预热请求失败')
  } finally {
    warming.value = false
  }
}

onMounted(() => {
  loadAvailability()
  loadCost()
})
</script>

<template>
  <div class="aiops-availability-view">
    <PageHeader title="AI 可用性监控" subtitle="LLM 后端状态/响应时间/错误率/降级链/成本" />

    <n-space vertical size="medium">
      <n-card size="small">
        <n-space justify="space-between" align="center">
          <n-space>
            <n-button type="primary" :loading="warming" @click="warmup">
              模型预热
            </n-button>
            <n-button quaternary @click="loadAvailability">刷新检测</n-button>
          </n-space>
          <span style="font-size: 12px; color: var(--n-text-color-3)">
            预热避免首次调用冷启动延迟
          </span>
        </n-space>
      </n-card>

      <n-spin :show="loading">
        <n-grid :cols="3" :x-gap="16" :y-gap="16">
          <n-gi>
            <n-card>
              <n-statistic label="后端" :value="availability?.backend || '-'" />
            </n-card>
          </n-gi>
          <n-gi>
            <n-card>
              <n-statistic label="模型" :value="availability?.model || '-'" />
            </n-card>
          </n-gi>
          <n-gi>
            <n-card>
              <n-statistic label="可用性" :value="availability?.available ? '可用' : '不可用'">
                <template #prefix>
                  <span :style="{ color: availability?.available ? '#18a058' : '#d03050' }">●</span>
                </template>
              </n-statistic>
            </n-card>
          </n-gi>
          <n-gi>
            <n-card>
              <n-statistic label="响应时间(ms)" :value="availability?.response_ms ?? '-'" />
            </n-card>
          </n-gi>
          <n-gi>
            <n-card>
              <n-statistic label="错误率(%)" :value="availability?.metrics?.error_rate ?? 0" />
            </n-card>
          </n-gi>
          <n-gi>
            <n-card>
              <n-statistic label="总调用数" :value="availability?.metrics?.calls_total ?? 0" />
            </n-card>
          </n-gi>
        </n-grid>
      </n-spin>

      <n-card v-if="availability" title="详细信息" size="small">
        <n-descriptions :column="2" label-placement="left" bordered size="small">
          <n-descriptions-item label="后端">
            {{ availability.backend }}
          </n-descriptions-item>
          <n-descriptions-item label="模型">
            {{ availability.model }}
          </n-descriptions-item>
          <n-descriptions-item label="响应时间">
            {{ availability.response_ms }} ms
          </n-descriptions-item>
          <n-descriptions-item label="错误">
            <n-tag :type="availability.error ? 'error' : 'success'">
              {{ availability.error || '无错误' }}
            </n-tag>
          </n-descriptions-item>
          <n-descriptions-item label="降级链">
            <n-tag v-for="fb in availability.fallbacks" :key="fb" size="small" style="margin-right: 4px">
              {{ fb }}
            </n-tag>
            <span v-if="!availability.fallbacks?.length" style="color: var(--n-text-color-3)">无</span>
          </n-descriptions-item>
          <n-descriptions-item label="并发限制">
            {{ availability.concurrency_limit }}
          </n-descriptions-item>
          <n-descriptions-item label="编译并发">
            {{ availability.compile_concurrency }}
          </n-descriptions-item>
        </n-descriptions>
      </n-card>

      <n-card v-if="cost" title="AI 成本统计" size="small">
        <n-grid :cols="3" :x-gap="16">
          <n-gi>
            <n-statistic label="总调用数" :value="cost.total_calls || 0" />
          </n-gi>
          <n-gi>
            <n-statistic label="总 Token" :value="cost.total_tokens || 0" />
          </n-gi>
          <n-gi>
            <n-statistic label="总成本($)" :value="cost.total_cost || 0" />
          </n-gi>
        </n-grid>
        <n-card v-if="cost.by_backend?.length" title="按后端分组" size="small" style="margin-top: 12px">
          <n-space>
            <n-tag v-for="b in cost.by_backend" :key="b.backend" size="small">
              {{ b.backend }}: {{ b.calls }} 调用 / ${{ b.cost }}
            </n-tag>
          </n-space>
        </n-card>
      </n-card>
    </n-space>
  </div>
</template>

<style scoped>
.aiops-availability-view {
  padding: 16px;
}
</style>
