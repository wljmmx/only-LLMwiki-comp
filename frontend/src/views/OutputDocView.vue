<script setup lang="ts">
import { ref, computed, onMounted, watch } from 'vue'
import {
  NCard, NTag, NSpace, NButton, NSelect, NInput, NAlert, NDivider,
  NDataTable, NModal, NSpin, NRadioGroup, NRadio, NCheckbox, useMessage,
} from 'naive-ui'
import { getAuthToken } from '@/api/index'
import { getWikiTopicTree } from '@/api/wiki'
import PageHeader from '@/components/common/PageHeader.vue'

const message = useMessage()
const isAuthenticated = computed(() => !!getAuthToken())

// ── 状态 ──
const loading = ref(false)
const generating = ref(false)
const generatedDocs = ref<any[]>([])
const selectedTemplate = ref<string | null>(null)
const systemName = ref('')
const customTitle = ref('')
const previewContent = ref('')
const showPreview = ref(false)

// ── P0-fix: 文档生成配置 ──
const wikiScope = ref<'all' | 'topic' | 'slugs'>('all')
const selectedTopics = ref<string[]>([])       // wikiScope=topic 时多选主题
const topicOptions = ref<{ label: string; value: string }[]>([])
const pageSearch = ref('')
const selectedSlugs = ref<string[]>([])        // wikiScope=slugs 时指定页面
const slugOptions = ref<{ label: string; value: string }[]>([])
const outputFormat = ref<'markdown' | 'docx' | 'html'>('markdown')
const organizeBy = ref<'template' | 'topic' | 'structure'>('template')
const showStructurePreview = ref(false)
const structurePreview = ref<any>(null)
const previewing = ref(false)

// ── 模板列表（动态从后端加载）──
const templateOptions = ref<{ label: string; value: string }[]>([])

async function loadTemplates() {
  try {
    const token = getAuthToken()
    const resp = await fetch('/api/output/templates', {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    if (resp.ok) {
      const data = await resp.json()
      templateOptions.value = (data.templates || []).map((t: any) => ({
          label: `${t.name}（${t.document_type}）`,
          value: t.template_id,
        }))
    }
  } catch {
    // 后端不可达时静默
  }
}

// ── 主题列表（来自语义主题树）──
async function loadTopics() {
  try {
    const token = getAuthToken()
    const tree = await getWikiTopicTree()
    topicOptions.value = (tree.topics || []).map((t: any) => ({
        label: `${t.name}（${t.count} 页）`,
        value: t.name,
      }))
  } catch {
    // 静默
  }
}

// ── 页面 slug 列表（用于指定页面范围）──
const allSlugOptions = computed(() => slugOptions.value)
const filteredSlugOptions = computed(() => {
  const q = pageSearch.value.trim().toLowerCase()
  if (!q) return allSlugOptions.value
  return allSlugOptions.value.filter(o => o.label.toLowerCase().includes(q))
})

async function loadSlugs() {
  try {
    const token = getAuthToken()
    const resp = await fetch('/api/llm-wiki/pages?limit=200', {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    if (resp.ok) {
      const data = await resp.json()
      slugOptions.value = (data.pages || []).map((p: any) => ({
          label: `${p.title}（${p.type}）`,
          value: p.slug,
        }))
    }
  } catch {
    // 静默
  }
}

// ── 已生成文档列表 ──
const docColumns = [
  { title: '文档标题', key: 'title', ellipsis: { tooltip: true } },
  { title: '模板', key: 'template_name', width: 120 },
  { title: '生成时间', key: 'generated_at', width: 180 },
  { title: '操作', key: 'actions', width: 200 },
]

async function loadGeneratedDocs() {
  loading.value = true
  try {
    const token = getAuthToken()
    const resp = await fetch('/api/output/docs', {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    if (resp.ok) {
      const data = await resp.json()
      generatedDocs.value = data.docs || []
    }
  } catch {
    // 后端不可达时静默
  } finally {
    loading.value = false
  }
}

// ── 结构预览（生成前确认 Wiki 范围 + 章节大纲 + 匹配页面数）──
async function previewStructure() {
  if (!selectedTemplate.value) {
    message.warning('请选择文档模板')
    return
  }
  previewing.value = true
  try {
    const token = getAuthToken()
    const resp = await fetch('/api/output/preview', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify({
        template_id: selectedTemplate.value,
        wiki_scope: wikiScope.value,
        topic: selectedTopics.value[0] || '',  // 预览取首个主题
        slugs: selectedSlugs.value,
        organize_by: organizeBy.value,
      }),
    })
    if (resp.ok) {
      structurePreview.value = await resp.json()
      showStructurePreview.value = true
    } else {
      const err = await resp.json().catch(() => ({}))
      message.error(err.detail || '预览失败')
    }
  } catch (e: any) {
    message.error(e.message || '预览请求失败')
  } finally {
    previewing.value = false
  }
}

// ── 生成文档 ──
async function generateDocument() {
  if (!selectedTemplate.value) {
    message.warning('请选择文档模板')
    return
  }
  if (wikiScope.value === 'topic' && selectedTopics.value.length === 0) {
    message.warning('请选择至少一个主题')
    return
  }
  if (wikiScope.value === 'slugs' && selectedSlugs.value.length === 0) {
    message.warning('请选择至少一个页面')
    return
  }
  generating.value = true
  try {
    const token = getAuthToken()
    const resp = await fetch('/api/output/generate', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify({
        template_id: selectedTemplate.value,
        system_name: systemName.value || undefined,
        custom_title: customTitle.value || undefined,
        wiki_scope: wikiScope.value,
        topic: selectedTopics.value[0] || '',
        slugs: selectedSlugs.value,
        output_format: outputFormat.value,
        organize_by: organizeBy.value,
      }),
    })
    if (resp.ok) {
      const data = await resp.json()
      message.success(`文档生成成功（${data.output_format || 'markdown'}）`)
      previewContent.value = data.content || ''
      showPreview.value = true
      await loadGeneratedDocs()
    } else {
      const err = await resp.json().catch(() => ({}))
      message.error(err.detail || '生成失败')
    }
  } catch (e: any) {
    message.error(e.message || '生成请求失败')
  } finally {
    generating.value = false
  }
}

function downloadDoc(docId: string, format: string = 'markdown') {
  const token = getAuthToken()
  const url = `/api/output/docs/${docId}/download?format=${format}`
  if (token) {
    const a = document.createElement('a')
    a.href = url
    const ext = format === 'docx' ? 'docx' : format === 'html' ? 'html' : 'md'
    a.download = `${docId}.${ext}`
    document.body.appendChild(a)
    a.click()
    a.remove()
  } else {
    window.open(url, '_blank')
  }
}

function viewDoc(docId: string) {
  const token = getAuthToken()
  fetch(`/api/output/docs/${docId}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  })
    .then(r => r.json())
    .then(data => {
      previewContent.value = data.content || ''
      showPreview.value = true
    })
    .catch(() => message.error('加载文档失败'))
}

onMounted(() => {
  loadGeneratedDocs()
  loadTemplates()
  loadTopics()
  loadSlugs()
})
</script>

<template>
  <div class="output-doc-view">
    <PageHeader title="文档生成" subtitle="基于 Wiki 知识库生成标准化输出文档" />

    <n-space vertical size="medium">
      <!-- 生成表单 -->
      <n-card title="生成新文档" size="small">
        <n-space vertical size="medium">
          <!-- 1. 模板选择 -->
          <n-space align="center">
            <span class="field-label">文档模板</span>
            <n-select
              v-model:value="selectedTemplate"
              :options="templateOptions"
              placeholder="选择文档模板"
              style="width: 320px"
              clearable
            />
          </n-space>

          <!-- 2. Wiki 范围 -->
          <n-space align="center">
            <span class="field-label">Wiki 范围</span>
            <n-radio-group v-model:value="wikiScope" size="small">
              <n-radio value="all">全部页面</n-radio>
              <n-radio value="topic">按主题</n-radio>
              <n-radio value="slugs">指定页面</n-radio>
            </n-radio-group>
          </n-space>

          <!-- 主题多选（按主题范围时显示） -->
          <n-select
            v-if="wikiScope === 'topic'"
            v-model:value="selectedTopics"
            :options="topicOptions"
            multiple
            filterable
            placeholder="选择一个或多个主题（来自语义主题树）"
            style="width: 100%"
            :max-tag-count="3"
          />

          <!-- 指定页面（指定页面范围时显示） -->
          <template v-if="wikiScope === 'slugs'">
            <n-input
              v-model:value="pageSearch"
              placeholder="搜索页面标题..."
              style="width: 100%"
              size="small"
            />
            <n-select
              v-model:value="selectedSlugs"
              :options="filteredSlugOptions"
              multiple
              filterable
              placeholder="选择参与生成的 Wiki 页面"
              style="width: 100%"
              :max-tag-count="3"
            />
          </template>

          <!-- 3. 组织逻辑 -->
          <n-space align="center">
            <span class="field-label">组织逻辑</span>
            <n-radio-group v-model:value="organizeBy" size="small">
              <n-radio value="template">按模板章节</n-radio>
              <n-radio value="topic">按主题聚合</n-radio>
              <n-radio value="structure">按文档结构</n-radio>
            </n-radio-group>
          </n-space>

          <!-- 4. 输出格式 -->
          <n-space align="center">
            <span class="field-label">输出格式</span>
            <n-radio-group v-model:value="outputFormat" size="small">
              <n-radio value="markdown">Markdown</n-radio>
              <n-radio value="docx">Word (docx)</n-radio>
              <n-radio value="html">HTML</n-radio>
            </n-radio-group>
          </n-space>

          <!-- 5. 标题与系统 -->
          <n-space>
            <n-input
              v-model:value="systemName"
              placeholder="目标系统名称（可选）"
              style="width: 220px"
              clearable
            />
            <n-input
              v-model:value="customTitle"
              placeholder="自定义标题（可选）"
              style="width: 260px"
              clearable
            />
          </n-space>

          <!-- 操作按钮 -->
          <n-space>
            <n-button
              quaternary
              :loading="previewing"
              :disabled="!selectedTemplate"
              @click="previewStructure"
            >
              预览结构
            </n-button>
            <n-button
              type="primary"
              :loading="generating"
              :disabled="!selectedTemplate"
              @click="generateDocument"
            >
              生成文档
            </n-button>
          </n-space>

          <n-alert type="info" :bordered="false" v-if="selectedTemplate">
            范围：{{ wikiScope === 'all' ? '全部 Wiki 页面' : wikiScope === 'topic' ? `${selectedTopics.length} 个主题` : `${selectedSlugs.length} 个页面` }}
            ｜ 组织：{{ organizeBy === 'template' ? '按模板章节' : organizeBy === 'topic' ? '按主题聚合' : '按文档结构' }}
            ｜ 格式：{{ outputFormat.toUpperCase() }}
          </n-alert>
        </n-space>
      </n-card>

      <!-- 已生成文档列表 -->
      <n-card title="已生成文档" size="small">
        <n-dataTable
          :columns="docColumns"
          :data="generatedDocs"
          :loading="loading"
          :bordered="false"
          size="small"
          :emptyText="'暂无生成文档'"
        >
          <template #empty>
            <n-space vertical align="center">
              <span>暂无生成文档</span>
              <span style="color: var(--n-text-color-disabled); font-size: 12px">
                选择模板与范围，点击「生成文档」创建第一份输出文档
              </span>
            </n-space>
          </template>
        </n-dataTable>
      </n-card>
    </n-space>

    <!-- 结构预览弹窗（生成前确认） -->
    <n-modal
      v-model:show="showStructurePreview"
      preset="card"
      title="结构预览（生成前确认）"
      style="width: 720px; max-height: 80vh"
      :mask-closable="true"
    >
      <div v-if="structurePreview" class="structure-preview">
        <n-alert :type="structurePreview.matched_total > 0 ? 'success' : 'warning'" :bordered="false">
          Wiki 范围：{{ structurePreview.wiki_scope === 'all' ? '全部' : structurePreview.wiki_scope === 'topic' ? `主题「${selectedTopics[0] || structurePreview.wiki_scope}」` : `${structurePreview.wiki_page_count} 个页面` }}
          ｜ 共 {{ structurePreview.wiki_page_count }} 页，{{ structurePreview.sections_total }} 个章节，匹配 {{ structurePreview.matched_total }} 页内容
        </n-alert>
        <n-divider style="margin: 12px 0" />
        <div v-for="(s, i) in structurePreview.sections" :key="i" class="section-row">
          <div class="section-title">
            {{ i + 1 }}. {{ s.title }}
            <n-tag size="tiny" :type="s.required ? 'primary' : 'default'">
              {{ s.required ? '必填' : '可选' }}
            </n-tag>
            <n-tag size="tiny" type="info">{{ s.matched_count }} 页匹配</n-tag>
          </div>
          <div v-if="s.matched_titles.length" class="section-titles">
            {{ s.matched_titles.join('、') }}
          </div>
          <div v-else class="section-titles empty">（无匹配内容，生成时将标注"待补充"）</div>
        </div>
        <n-divider style="margin: 12px 0" />
        <n-space justify="end">
          <n-button @click="showStructurePreview = false">取消</n-button>
          <n-button type="primary" @click="showStructurePreview = false; generateDocument()">
          确认并生成
        </n-button>
        </n-space>
      </div>
    </n-modal>

    <!-- 文档预览弹窗 -->
    <n-modal
      v-model:show="showPreview"
      preset="card"
      title="文档预览"
      style="width: 900px; max-height: 80vh"
      :mask-closable="true"
    >
      <div class="preview-content" v-html="previewContent" />
    </n-modal>
  </div>
</template>

<style scoped>
.output-doc-view {
  padding: 16px;
}

.field-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--n-text-color-2);
}

.structure-preview {
  max-height: 60vh;
  overflow-y: auto;
}

.section-row {
  margin-bottom: 10px;
}

.section-title {
  font-size: 14px;
  font-weight: 600;
  display: flex;
  align-items: center;
  gap: 8px;
}

.section-titles {
  font-size: 12px;
  color: var(--n-text-color-3);
  margin-top: 2px;
  padding-left: 8px;
}

.section-titles.empty {
  color: var(--n-text-color-disabled);
  font-style: italic;
}

.preview-content {
  max-height: 60vh;
  overflow-y: auto;
  padding: 16px;
  font-family: 'Monaco', 'Menlo', monospace;
  font-size: 13px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
  background: var(--n-color-embedded);
  border-radius: 8px;
}
</style>
