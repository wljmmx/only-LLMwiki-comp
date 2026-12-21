<script setup lang="ts">
import { ref, onMounted, h } from 'vue'
import {
  NCard, NButton, NSpace, NSpin, NDataTable, NTag, NInput,
  NAlert, useMessage, type DataTableColumns,
} from 'naive-ui'
import { getAuthToken } from '@/api/index'
import PageHeader from '@/components/common/PageHeader.vue'

const message = useMessage()
const loading = ref(false)
const saving = ref(false)
const strategy = ref<Record<string, string>>({})

const strategyCols: DataTableColumns = [
  {
    title: '配置项',
    key: 'key',
    width: 240,
    render(row: any) {
      return h('span', { style: 'font-weight: 600' }, row.key)
    },
  },
  {
    title: '说明',
    key: 'desc',
    width: 200,
  },
  {
    title: '当前值',
    key: 'value',
    width: 120,
    render(row: any) {
      return h(NTag, { type: row.value === 'true' ? 'success' : row.value === 'false' ? 'error' : 'info', size: 'small' }, {
        default: () => row.value,
      })
    },
  },
  {
    title: '操作',
    key: 'actions',
    width: 120,
    render(row: any) {
      return h(NButton, {
        size: 'small',
        quaternary: true,
        type: 'primary',
        onClick: () => startEdit(row.key, row.value),
      }, { default: () => '修改' })
    },
  },
]

const keyDescriptions: Record<string, string> = {
  correlate_window_minutes: '事件关联窗口（分钟）',
  max_events_per_correlation: '单次关联最大事件数',
  auto_runbook: '自动生成 Runbook 建议（true/false）',
  auto_close_hours: 'Incident 自动关闭时长（小时）',
  alert_severity_threshold: '告警严重度阈值（warning/critical）',
  compile_concurrency: '编译并发数',
  llm_concurrency_limit: 'LLM 并发限制',
  lint_blacklist_enabled: 'lint 黑名单过滤（true/false）',
  index_shard_excluded: '排除 index-shard lint 检查（true/false）',
}

const editKey = ref('')
const editValue = ref('')

function startEdit(key: string, current: string) {
  editKey.value = key
  editValue.value = current
}

async function saveValue() {
  if (!editKey.value || !editValue.value) return
  saving.value = true
  try {
    const token = getAuthToken()
    const resp = await fetch('/api/v1/aiops/strategy', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify({ key: editKey.value, value: editValue.value }),
    })
    if (resp.ok) {
      message.success(`${editKey.value} 已更新为 ${editValue.value}`)
      editKey.value = ''
      await loadStrategy()
    } else {
      message.error('更新失败')
    }
  } catch {
    message.error('请求失败')
  } finally {
    saving.value = false
  }
}

async function loadStrategy() {
  loading.value = true
  try {
    const token = getAuthToken()
    const resp = await fetch('/api/v1/aiops/strategy', {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    if (resp.ok) {
      const d = await resp.json()
      strategy.value = d.config || {}
    }
  } catch { /* silent */ } finally {
    loading.value = false
  }
}

onMounted(() => {
  loadStrategy()
})
</script>

<template>
  <div class="aiops-strategy-view">
    <PageHeader title="策略调整" subtitle="关联窗口/告警阈值/自动动作/并发配置" />

    <n-space vertical size="medium">
      <n-card size="small">
        <n-alert type="info" :bordered="false">
          维护人员调整 AIOps 策略参数：事件关联窗口、告警阈值、自动动作开关、并发配置等。
          修改后立即生效，影响后续事件关联与 Incident 处理流程。
        </n-alert>
      </n-card>

      <n-spin :show="loading">
        <n-data-table
          :columns="strategyCols"
          :data="Object.entries(strategy).map(([key, value]) => ({ key, value, desc: keyDescriptions[key] || key }))"
          :bordered="false"
          size="small"
        />
      </n-spin>

      <n-card v-if="editKey" title="修改配置" size="small">
        <n-space vertical>
          <n-space align="center">
            <span style="font-weight: 600">{{ editKey }}</span>
            <n-input v-model:value="editValue" placeholder="输入新值" style="width: 240px" />
            <n-button type="primary" :loading="saving" @click="saveValue">保存</n-button>
            <n-button quaternary @click="editKey = ''">取消</n-button>
          </n-space>
        </n-space>
      </n-card>
    </n-space>
  </div>
</template>

<style scoped>
.aiops-strategy-view {
  padding: 16px;
}
</style>
