<script setup lang="ts">
import { ref, onMounted, h } from 'vue'
import {
  NCard, NButton, NSpace, NStatistic, NGrid, NGi, NTag, NSpin,
  NDataTable, NAlert, NSelect, NInput, NInputNumber, NDescriptions, NDescriptionsItem,
  useMessage, type DataTableColumns,
} from 'naive-ui'
import { getAuthToken } from '@/api/index'
import PageHeader from '@/components/common/PageHeader.vue'

const message = useMessage()
const loading = ref(false)
const models = ref<any>(null)
const stageConfig = ref<Record<string, any>>({})
const recommendations = ref<any[]>([])
const benchmarkResults = ref<any[]>([])
const benchmarking = ref(false)
const editStage = ref('')
const editBackend = ref('')
const editModel = ref('')
const editTemp = ref(0.3)
const editMaxTokens = ref(4096)
const editThink = ref(-1)
const switchBackend = ref('ollama')
const switchModel = ref('')
const benchBackend = ref<'ollama' | 'vllm' | 'openai_compat'>('ollama')
const benchTemp = ref(0.3)
const benchMaxTokens = ref(4096)

async function loadModels() {
  loading.value = true
  try {
    const token = getAuthToken()
    const resp = await fetch('/api/v1/aiops/models', {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    if (resp.ok) {
      const d = await resp.json()
      models.value = d
      stageConfig.value = d.stage_config || {}
    }
  } catch { /* silent */ } finally {
    loading.value = false
  }
}

async function loadRecommend() {
  try {
    const token = getAuthToken()
    const resp = await fetch('/api/v1/aiops/models/recommend', {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    if (resp.ok) {
      const d = await resp.json()
      recommendations.value = d.recommendations || []
    }
  } catch { /* silent */ }
}

async function doSwitchModel(backend: string, model: string) {
  try {
    const token = getAuthToken()
    const resp = await fetch('/api/v1/aiops/models/switch', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify({ backend, model }),
    })
    if (resp.ok) {
      const d = await resp.json()
      if (d.error) {
        message.error(d.error)
      } else {
        message.success(`已切换到 ${d.backend} / ${d.model}，需重启后端生效`)
        await loadModels()
      }
    }
  } catch {
    message.error('切换请求失败')
  }
}

async function updateStageConfig() {
  if (!editStage.value || (!editBackend.value && !editModel.value)) return
  try {
    const token = getAuthToken()
    const resp = await fetch('/api/v1/aiops/models/stage-config', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify({
        stage: editStage.value,
        backend: editBackend.value,
        model: editModel.value,
        temperature: editTemp.value,
        max_tokens: editMaxTokens.value,
        think: editThink.value,
      }),
    })
    if (resp.ok) {
      message.success(`${editStage.value} 已配置`)
      editBackend.value = ''
      editModel.value = ''
      editTemp.value = 0.3
      editMaxTokens.value = 4096
      editThink.value = -1
      await loadModels()
    }
  } catch {
    message.error('配置请求失败')
  }
}

async function runBenchmark() {
  benchmarking.value = true
  benchmarkResults.value = []
  try {
    const token = getAuthToken()
    // P0-fix: 按所选后端取可用模型（ollama 本地列表；vllm/openai 用配置模型）
    let testModels: string[] = []
    if (benchBackend.value === 'ollama') {
      testModels = models.value?.backends?.ollama?.available_models?.slice(0, 5) || []
    } else {
      const bk = models.value?.backends?.[benchBackend.value]
      testModels = bk?.model ? [bk.model] : []
    }
    if (!testModels.length) {
      message.warning('该后端无可用模型，请先配置')
      benchmarking.value = false
      return
    }
    const resp = await fetch('/api/v1/aiops/models/benchmark', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify({
        models: testModels,
        backend: benchBackend.value,
        prompt: '请用一句话总结运维知识管理的核心价值。',
        temperature: benchTemp.value,
        max_tokens: benchMaxTokens.value,
      }),
    })
    if (resp.ok) {
      const d = await resp.json()
      benchmarkResults.value = d.results || []
      message.success(`基准测试完成：${d.tested} 个模型`)
    }
  } catch {
    message.error('基准测试失败')
  } finally {
    benchmarking.value = false
  }
}

const stageLabels: Record<string, string> = {
  summary: '摘要模型',
  compile: '编写/编译模型',
  review: '审核校验模型',
  classify: '段落分类模型',
  qa: '问答模型',
  doc_gen: '文档生成模型',
}

const stageCols: DataTableColumns = [
  {
    title: '阶段',
    key: 'stage',
    width: 130,
    render(row: any) {
      return h('span', { style: 'font-weight: 600' }, stageLabels[row.stage] || row.stage)
    },
  },
  {
    title: '后端',
    key: 'backend',
    width: 110,
    render(row: any) {
      return h(NTag, { type: 'info', size: 'small' }, { default: () => row.backend || '默认' })
    },
  },
  {
    title: '模型',
    key: 'model',
    width: 150,
    render(row: any) {
      return h('span', null, row.model || '默认')
    },
  },
  {
    title: '温度',
    key: 'temperature',
    width: 80,
    render(row: any) {
      return h('span', null, row.temperature >= 0 ? row.temperature : '默认')
    },
  },
  {
    title: 'MaxTokens',
    key: 'max_tokens',
    width: 90,
    render(row: any) {
      return h('span', null, row.max_tokens > 0 ? row.max_tokens : '默认')
    },
  },
  {
    title: '思考',
    key: 'think',
    width: 80,
    render(row: any) {
      if (row.think === 0) return h(NTag, { type: 'error', size: 'small' }, { default: () => '关闭' })
      if (row.think === 1) return h(NTag, { type: 'success', size: 'small' }, { default: () => '开启' })
      return h('span', { style: 'color: var(--n-text-color-3)' }, '默认')
    },
  },
  {
    title: '操作',
    key: 'actions',
    width: 100,
    render(row: any) {
      return h(NButton, {
        size: 'small',
        quaternary: true,
        type: 'primary',
        onClick: () => { editStage.value = row.stage; editBackend.value = row.backend || ''; editModel.value = row.model || ''; editTemp.value = row.temperature ?? 0.3; editMaxTokens.value = row.max_tokens ?? 4096; editThink.value = row.think ?? -1 }
      }, { default: () => '配置' })
    },
  },
]

const benchmarkCols: DataTableColumns = [
  { title: '模型', key: 'model', width: 160 },
  {
    title: '可用',
    key: 'available',
    width: 80,
    render(row: any) {
      return h(NTag, { type: row.available ? 'success' : 'error', size: 'small' }, { default: () => row.available ? '是' : '否' })
    },
  },
  { title: '响应(ms)', key: 'response_ms', width: 100 },
  { title: '内容长度', key: 'content_len', width: 100 },
  { title: '预览', key: 'preview', ellipsis: { tooltip: true } },
]

const recommendCols: DataTableColumns = [
  { title: '场景', key: 'scenario', width: 200 },
  { title: '建议后端', key: 'suggested_backend', width: 140 },
  { title: '建议模型', key: 'suggested_model', width: 180 },
  { title: '理由', key: 'reason', ellipsis: { tooltip: true } },
  {
    title: '可用',
    key: 'available',
    width: 80,
    render(row: any) {
      return h(NTag, { type: row.available ? 'success' : 'default', size: 'small' }, { default: () => row.available ? '是' : '否' })
    },
  },
]

onMounted(() => {
  loadModels()
  loadRecommend()
})
</script>

<template>
  <div class="aiops-tuning-view">
    <PageHeader title="AI 能力调优" subtitle="模型管理/切换/多模型分工/性能测试/场景推荐" />

    <n-space vertical size="medium">
      <!-- 模型注册表 -->
      <n-card title="模型注册表" size="small">
        <n-spin :show="loading">
          <n-descriptions v-if="models" :column="2" label-placement="left" bordered size="small">
            <n-descriptions-item label="活跃后端">
              <n-tag type="success">{{ models.active_backend }}</n-tag>
            </n-descriptions-item>
            <n-descriptions-item label="活跃模型">
              {{ models.active_model }}
            </n-descriptions-item>
            <n-descriptions-item label="Embedding 模型">
              {{ models.embedding_model }}
            </n-descriptions-item>
            <n-descriptions-item label="降级链">
              <n-tag v-for="fb in models.fallback_backends" :key="fb" size="small" style="margin-right: 4px">
                {{ fb }}
              </n-tag>
              <span v-if="!models.fallback_backends?.length" style="color: var(--n-text-color-3)">无</span>
            </n-descriptions-item>
          </n-descriptions>

          <!-- Ollama 可用模型 -->
          <n-card v-if="models?.backends?.ollama?.available_models?.length" title="Ollama 可用模型" size="small" style="margin-top: 12px">
            <n-space>
              <n-tag v-for="m in models.backends.ollama.available_models" :key="m" size="small" style="margin: 2px">
                {{ m }}
              </n-tag>
            </n-space>
          </n-card>

          <!-- 模型切换 -->
          <n-space style="margin-top: 12px">
            <n-select
              v-model:value="switchBackend"
              :options="[
                { label: 'Ollama (本地)', value: 'ollama' },
                { label: 'vLLM (本地 GPU)', value: 'vllm' },
                { label: 'OpenAI 兼容 (云端)', value: 'openai_compat' },
              ]"
              placeholder="选择后端"
              style="width: 200px"
              size="small"
            />
            <n-input
              v-model:value="switchModel"
              placeholder="模型名（空=默认）"
              style="width: 200px"
              size="small"
            />
            <n-button type="primary" size="small" @click="doSwitchModel(switchBackend, switchModel)">
              切换模型
            </n-button>
          </n-space>
        </n-spin>
      </n-card>

      <!-- 多模型分工配置 -->
      <n-card title="多模型分工配置" size="small">
        <n-alert type="info" :bordered="false" style="margin-bottom: 12px">
          为流程各阶段配置不同模型：摘要用快模型、编写用强模型、审核用精确模型，实现多模型分工/MoA。
        </n-alert>
        <n-data-table
          :columns="stageCols"
          :data="Object.entries(stageConfig).map(([stage, cfg]: any) => ({ stage, ...cfg }))"
          :bordered="false"
          size="small"
        />
        <n-card v-if="editStage" title="配置模型" size="small" style="margin-top: 12px">
          <n-space align="center">
            <span style="font-weight: 600">{{ stageLabels[editStage] || editStage }}</span>
            <n-select
              v-model:value="editBackend"
              :options="[
                { label: 'Ollama', value: 'ollama' },
                { label: 'vLLM', value: 'vllm' },
                { label: 'OpenAI 兼容', value: 'openai_compat' },
              ]"
              placeholder="后端"
              style="width: 150px"
              size="small"
            />
            <n-input v-model:value="editModel" placeholder="模型名（空=默认）" style="width: 180px" size="small" />
            <n-select
              v-model:value="editThink"
              :options="[
                { label: '思考:默认', value: -1 },
                { label: '思考:关闭', value: 0 },
                { label: '思考:开启', value: 1 },
              ]"
              style="width: 120px"
              size="small"
            />
            <n-input-number v-model:value="editTemp" :min="0" :max="2" :step="0.1" placeholder="温度" style="width: 110px" size="small" />
            <n-input-number v-model:value="editMaxTokens" :min="16" :max="8192" :step="16" placeholder="Max tokens" style="width: 130px" size="small" />
            <n-button type="primary" size="small" @click="updateStageConfig">保存</n-button>
            <n-button quaternary size="small" @click="editStage = ''">取消</n-button>
          </n-space>
        </n-card>
      </n-card>

      <!-- 模型性能基准测试 -->
      <n-card title="模型性能基准测试" size="small">
        <n-space align="center" style="margin-bottom: 12px" wrap>
          <n-select
            v-model:value="benchBackend"
            :options="[
              { label: 'Ollama (本地)', value: 'ollama' },
              { label: 'vLLM (本地 GPU)', value: 'vllm' },
              { label: 'OpenAI 兼容 (云端)', value: 'openai_compat' },
            ]"
            style="width: 180px"
            size="small"
          />
          <n-button type="primary" :loading="benchmarking" @click="runBenchmark">
            一键测试模型
          </n-button>
          <n-input-number v-model:value="benchTemp" :min="0" :max="2" :step="0.1" placeholder="温度" style="width: 110px" size="small" />
          <n-input-number v-model:value="benchMaxTokens" :min="16" :max="4096" :step="16" placeholder="Max tokens" style="width: 130px" size="small" />
          <span style="font-size: 12px; color: var(--n-text-color-3)">
            测试响应时间/可用性/内容质量，为模型选择提供数据
          </span>
        </n-space>
        <n-data-table
          v-if="benchmarkResults.length"
          :columns="benchmarkCols"
          :data="benchmarkResults"
          :bordered="false"
          size="small"
        />
      </n-card>

      <!-- 场景化模型推荐 -->
      <n-card title="场景化模型推荐" size="small">
        <n-data-table
          :columns="recommendCols"
          :data="recommendations"
          :bordered="false"
          size="small"
        />
      </n-card>
    </n-space>
  </div>
</template>

<style scoped>
.aiops-tuning-view {
  padding: 16px;
}
</style>
