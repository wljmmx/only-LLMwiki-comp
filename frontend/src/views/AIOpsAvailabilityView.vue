<script setup lang="ts">
import { ref, onMounted, h } from 'vue'
import {
  NCard, NButton, NSpace, NStatistic, NGrid, NGi, NTag, NSpin,
  NDescriptions, NDescriptionsItem, NAlert, useMessage,
} from 'naive-ui'
import { getAuthToken } from '@/api/index'
import PageHeader from '@/components/common/PageHeader.vue'

const message = useMessage()
const loading = ref(false)
const infra = ref<any>(null)

async function loadInfra() {
  loading.value = true
  try {
    const token = getAuthToken()
    const resp = await fetch('/api/v1/aiops/infra-health', {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    if (resp.ok) infra.value = await resp.json()
  } catch { /* silent */ } finally {
    loading.value = false
  }
}

onMounted(() => {
  loadInfra()
  setInterval(loadInfra, 30000) // 30s 自动刷新
})
import { onUnmounted } from 'vue'
let timer: any
onMounted(() => { timer = setInterval(loadInfra, 30000) })
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <div class="aiops-infra-view">
    <PageHeader title="AI 可用性" subtitle="基础设施健康 + LLM 后端连通 + 模型注册表" />

    <n-space vertical size="medium">
      <n-card size="small">
        <n-space justify="space-between" align="center">
          <n-button type="primary" @click="loadInfra">刷新检测</n-button>
          <span style="font-size: 12px; color: var(--n-text-color-3)">每 30 秒自动刷新</span>
        </n-space>
      </n-card>

      <n-spin :show="loading">
        <!-- 操作系统资源 -->
        <n-card v-if="infra?.os" title="操作系统资源" size="small">
          <n-grid :cols="4" :x-gap="16">
            <n-gi>
              <n-statistic label="CPU 使用率" :value="infra.os.cpu_percent + '%'">
                <template #prefix>
                  <span :style="{ color: infra.os.cpu_percent > 80 ? '#d03050' : '#18a058' }">●</span>
                </template>
              </n-statistic>
            </n-gi>
            <n-gi>
              <n-statistic label="内存使用率" :value="infra.os.mem_percent + '%'">
                <template #prefix>
                  <span :style="{ color: infra.os.mem_percent > 80 ? '#d03050' : '#18a058' }">●</span>
                </template>
              </n-statistic>
            </n-gi>
            <n-gi>
              <n-statistic label="内存(GB)" :value="`${infra.os.mem_used_gb} / ${infra.os.mem_total_gb}`" />
            </n-gi>
            <n-gi>
              <n-statistic label="磁盘(GB)" :value="`${infra.os.disk_used_gb} / ${infra.os.disk_total_gb}`" />
            </n-gi>
          </n-grid>
        </n-card>

        <!-- 数据库 -->
        <n-card v-if="infra?.databases" title="数据库" size="small">
          <n-space>
            <n-tag v-for="(db, name) in infra.databases" :key="name" size="small">
              {{ name }}: {{ db.size_mb }} MB
            </n-tag>
          </n-space>
        </n-card>

        <!-- Neo4j -->
        <n-card v-if="infra?.neo4j" title="Neo4j 图谱" size="small">
          <n-space align="center">
            <n-tag :type="infra.neo4j.available ? 'success' : 'error'">
              {{ infra.neo4j.available ? '可用' : '不可用' }}
            </n-tag>
            <span v-if="infra.neo4j.available">
              实体 {{ infra.neo4j.entities }} · 关系 {{ infra.neo4j.relations }}
            </span>
            <span v-else style="color: var(--n-text-color-3)">
              {{ infra.neo4j.error || '连接失败' }}
            </span>
          </n-space>
        </n-card>

        <!-- LLM 后端 -->
        <n-card v-if="infra?.llm" title="LLM 后端" size="small">
          <n-space align="center">
            <n-tag :type="infra.llm.available ? 'success' : 'error'">
              {{ infra.llm.available ? '可用' : '不可用' }}
            </n-tag>
            <n-tag type="info">{{ infra.llm.backend }} · {{ infra.llm.model }}</n-tag>
            <span v-if="infra.llm.available">
              响应 {{ infra.llm.response_ms }} ms
            </span>
            <span v-else style="color: var(--n-text-color-3)">
              {{ infra.llm.error || '连接失败' }}
            </span>
          </n-space>
        </n-card>

        <!-- 文件系统 -->
        <n-card v-if="infra?.filesystem" title="文件系统" size="small">
          <n-descriptions :column="2" label-placement="left" bordered size="small">
            <n-descriptions-item label="数据目录">
              {{ infra.filesystem.data_dir }}
            </n-descriptions-item>
            <n-descriptions-item label="上传目录">
              {{ infra.filesystem.uploads_exists ? '存在' : '不存在' }}
            </n-descriptions-item>
            <n-descriptions-item label="图片附件数">
              {{ infra.filesystem.media_count }}
            </n-descriptions-item>
            <n-descriptions-item label="输出目录">
              {{ infra.filesystem.output_exists ? '存在' : '不存在' }}
            </n-descriptions-item>
          </n-descriptions>
        </n-card>
      </n-spin>
    </n-space>
  </div>
</template>

<style scoped>
.aiops-infra-view {
  padding: 16px;
}
</style>
