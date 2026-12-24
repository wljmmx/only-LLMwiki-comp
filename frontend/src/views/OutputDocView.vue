<script setup lang="ts">
import { ref, computed, onMounted, h } from 'vue'
import {
  NCard, NTag, NSpace, NButton, NSelect, NInput, NAlert, NDivider,
  NDataTable, NModal, NSpin, NRadioGroup, NRadio, NCheckbox, useMessage,
} from 'naive-ui'
import { getAuthToken } from '@/api/index'
import PageHeader from '@/components/common/PageHeader.vue'

const message = useMessage()
const isAuthenticated = computed(() => !!getAuthToken())

// ── 状态 ──
const loading = ref(false)
const generating = ref(false)
const generatedDocs = ref<any[]>([])

// ── 1. 目标输入（参考问答模式）──
const goal = ref('')
const recalling = ref(false)
const recalledPages = ref<any[]>([])      // 自动召回的页面
const selectedSlugs = ref<string[]>([])   // 人工筛选后保留的页面

// ── 2. 模板与格式 ──
const templateOptions = ref<{ label: string; value: string }[]>([])
const selectedTemplate = ref<string | null>(null)
const outputFormat = ref<'markdown' | 'docx' | 'html' | 'pdf' | 'okf'>('markdown')
const organizeBy = ref<'template' | 'topic' | 'structure'>('template')
const customTitle = ref('')
const outputDir = ref('')  // P0-fix: 输出目录（可指定生成路径）

// ── 3. 预览 ──
const showStructurePreview = ref(false)
const structurePreview = ref<any>(null)
const previewing = ref(false)
const previewContent = ref('')
const showPreview = ref(false)

// ── 模板列表 ──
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
  } catch { /* silent */ }
}

// ── 召回相关页面（输入目标后自动召回）──
async function recallPages() {
  if (!goal.value.trim()) {
    message.warning('请输入文档生成目标')
    return
  }
  recalling.value = true
  recalledPages.value = []
  selectedSlugs.value = []
  try {
    const token = getAuthToken()
    const resp = await fetch('/api/output/recall', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify({ goal: goal.value.trim(), limit: 20 }),
    })
    if (resp.ok) {
      const data = await resp.json()
      recalledPages.value = data.pages || []
      // 默认全选召回结果
      selectedSlugs.value = recalledPages.value.map((p: any) => p.slug)
      if (recalledPages.value.length === 0) {
        message.warning('未召回相关页面，请调整目标描述')
      } else {
        message.success(`召回 ${recalledPages.value.length} 个相关页面`)
      }
    } else {
      const err = await resp.json().catch(() => ({}))
      message.error(err.detail || '召回失败')
    }
  } catch (e: any) {
    message.error(e.message || '召回请求失败')
  } finally {
    recalling.value = false
  }
}

// ── 全选/取消全选 ──
function toggleSelectAll() {
  if (selectedSlugs.value.length === recalledPages.value.length) {
    selectedSlugs.value = []
  } else {
    selectedSlugs.value = recalledPages.value.map((p: any) => p.slug)
  }
}

// ── 结构预览 ──
async function previewStructure() {
  if (!selectedTemplate.value) {
    message.warning('请选择文档模板')
    return
  }
  if (selectedSlugs.value.length === 0) {
    message.warning('请至少选择一个 Wiki 页面')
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
        wiki_scope: 'slugs',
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
  if (selectedSlugs.value.length === 0) {
    message.warning('请至少选择一个 Wiki 页面')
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
        wiki_scope: 'slugs',
        slugs: selectedSlugs.value,
        output_format: outputFormat.value,
        organize_by: organizeBy.value,
        custom_title: customTitle.value || undefined,
        output_dir: outputDir.value || undefined,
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

// ── 已生成文档列表 ──
const docColumns = [
  { title: '文档标题', key: 'title', ellipsis: { tooltip: true } },
  { title: '模板', key: 'template_name', width: 120 },
  { title: '生成时间', key: 'generated_at', width: 180 },
  {
    title: '操作',
    key: 'actions',
    width: 180,
    render: (row: any) => {
      const tag = h(
        'span',
        null,
        [
          h(NButton, {
            size: 'tiny',
            quaternary: true,
            type: 'primary',
            onClick: () => viewDoc(row.doc_id),
          }, () => '查看'),
          h(NButton, {
            size: 'tiny',
            quaternary: true,
            type: 'info',
            style: 'margin-left: 8px',
            onClick: () => openDoc(row.doc_id),
          }, () => '打开'),
          h(NButton, {
            size: 'tiny',
            quaternary: true,
            type: 'error',
            style: 'margin-left: 8px',
            onClick: () => deleteDoc(row.doc_id),
          }, () => '删除'),
        ],
      )
      return tag
    },
  },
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
  } catch { /* silent */ } finally {
    loading.value = false
  }
}

function downloadDoc(docId: string, format: string = 'markdown') {
  const token = getAuthToken()
  const url = `/api/output/docs/${docId}/download?format=${format}`
  if (token) {
    const a = document.createElement('a')
    a.href = url
    const ext = format === 'docx' ? 'docx' : format === 'html' ? 'html' : format === 'pdf' ? 'pdf' : format === 'okf' ? 'okf.md' : 'md'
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

// P0-fix: 直接通过界面打开文档（新标签页）
function openDoc(docId: string) {
  const token = getAuthToken()
  const url = `/api/output/docs/${docId}/download?format=markdown`
  if (token) {
    window.open(url, '_blank')
  } else {
    window.open(url, '_blank')
  }
}

// P0-fix: 删除已生成文档（文件 + 记录）
async function deleteDoc(docId: string) {
  try {
    const token = getAuthToken()
    const resp = await fetch(`/api/output/docs/${docId}`, {
      method: 'DELETE',
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    if (resp.ok) {
      message.success('文档已删除')
      await loadGeneratedDocs()
    } else {
      message.error('删除失败')
    }
  } catch {
    message.error('删除请求失败')
  }
}

// ── P0-fix: 补充添加范围外的 Wiki 页面 ──
const allWikiPages = ref<any[]>([])        // 全部 wiki 页面（补充选择源）
const showAddPages = ref(false)            // 补充添加弹窗
const addPageSearch = ref('')
const addPageSelected = ref<string[]>([])
const addPageOptions = computed(() => {
  const q = addPageSearch.value.trim().toLowerCase()
  const selected = new Set([...recalledPages.value.map((p: any) => p.slug), ...selectedSlugs.value])
  let list = allWikiPages.value.filter(p => !selected.has(p.slug))
  if (q) list = list.filter(p => (p.title || '').toLowerCase().includes(q) || (p.slug || '').toLowerCase().includes(q))
  return list.map((p: any) => ({ label: `${p.title}（${p.type}）`, value: p.slug }))
})

async function loadAllWikiPages() {
  try {
    const token = getAuthToken()
    const resp = await fetch('/api/llm-wiki/pages?limit=500', {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    if (resp.ok) {
      const data = await resp.json()
      allWikiPages.value = data.pages || []
    }
  } catch { /* silent */ }
}

function openAddPages() {
  if (allWikiPages.value.length === 0) {
    loadAllWikiPages()
  }
  addPageSearch.value = ''
  addPageSelected.value = []
  showAddPages.value = true
}

function confirmAddPages(added: string[]) {
  // 把补充页面合并进 recalledPages（去重），并默认选中
  const existing = new Set(recalledPages.value.map((p: any) => p.slug))
  for (const slug of added) {
    if (existing.has(slug)) continue
    const page = allWikiPages.value.find((p: any) => p.slug === slug)
    if (page) {
      recalledPages.value.push({
        slug: page.slug,
        title: page.title,
        type: page.type,
        score: 0,
        snippet: '',
        added: true,  // 标记为补充添加
      })
    }
  }
  // 确保补充的页面被选中
  for (const slug of added) {
    if (!selectedSlugs.value.includes(slug)) selectedSlugs.value.push(slug)
  }
  showAddPages.value = false
}

onMounted(() => {
  loadGeneratedDocs()
  loadTemplates()
})
</script>

<template>
  <div class="output-doc-view">
    <PageHeader title="文档生成" subtitle="输入目标 → 自动召回 Wiki → 人工筛选 → 套模板组织生成" />

    <n-space vertical size="medium">
      <!-- 步骤 1：输入目标 -->
      <n-card title="步骤 1：输入文档生成目标" size="small">
        <n-space vertical>
          <n-input
            v-model:value="goal"
            type="textarea"
            :rows="3"
            placeholder="描述你想生成的文档目标，例如：生成一份合作伙伴结算子系统的权限开通操作手册"
          />
          <n-space justify="end">
            <n-button
              type="primary"
              :loading="recalling"
              :disabled="!goal.trim()"
              @click="recallPages"
            >
              召回相关 Wiki 页面
            </n-button>
          </n-space>
        </n-space>
      </n-card>

      <!-- 步骤 2：人工筛选召回结果 -->
      <n-card v-if="recalledPages.length" title="步骤 2：筛选召回的 Wiki 页面" size="small">
        <n-space vertical>
          <n-space justify="space-between">
            <n-tag type="info">
              已召回 {{ recalledPages.length }} 个页面，已选 {{ selectedSlugs.length }} 个
            </n-tag>
            <n-space>
              <n-button size="small" quaternary @click="openAddPages">
                补充添加页面
              </n-button>
              <n-button size="small" quaternary @click="toggleSelectAll">
                {{ selectedSlugs.length === recalledPages.length ? '取消全选' : '全选' }}
              </n-button>
            </n-space>
          </n-space>
          <div class="page-list">
            <div
              v-for="p in recalledPages"
              :key="p.slug"
              class="page-item"
              :class="{ selected: selectedSlugs.includes(p.slug) }"
              @click="selectedSlugs.includes(p.slug) ? selectedSlugs = selectedSlugs.filter(s => s !== p.slug) : selectedSlugs.push(p.slug)"
            >
              <n-checkbox
                :checked="selectedSlugs.includes(p.slug)"
                @update:checked="selectedSlugs.includes(p.slug) ? selectedSlugs = selectedSlugs.filter(s => s !== p.slug) : selectedSlugs.push(p.slug)"
              />
              <span class="page-title">{{ p.title }}</span>
              <n-tag v-if="p.added" size="tiny" type="warning">补充</n-tag>
              <n-tag size="tiny" :type="p.type === 'runbook' ? 'success' : p.type === 'concept' ? 'info' : 'default'">
                {{ p.type }}
              </n-tag>
              <span class="page-score">{{ p.added ? '手动补充' : '相关度 ' + p.score }}</span>
            </div>
          </div>
        </n-space>
      </n-card>

      <!-- 步骤 3：选择模板与格式 -->
      <n-card v-if="selectedSlugs.length" title="步骤 3：选择模板与输出格式" size="small">
        <n-space vertical size="medium">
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
          <n-space align="center">
            <span class="field-label">组织逻辑</span>
            <n-radio-group v-model:value="organizeBy" size="small">
              <n-radio value="template">按模板章节</n-radio>
              <n-radio value="topic">按主题聚合</n-radio>
              <n-radio value="structure">按文档结构</n-radio>
            </n-radio-group>
          </n-space>
          <n-space align="center">
            <span class="field-label">输出格式</span>
            <n-radio-group v-model:value="outputFormat" size="small">
              <n-radio value="markdown">Markdown</n-radio>
              <n-radio value="docx">Word (docx)</n-radio>
              <n-radio value="html">HTML</n-radio>
              <n-radio value="pdf">PDF</n-radio>
              <n-radio value="okf">OKF</n-radio>
            </n-radio-group>
          </n-space>
          <n-input
            v-model:value="customTitle"
            placeholder="自定义标题（可选，留空则自动生成）"
            clearable
          />
          <n-input
            v-model:value="outputDir"
            placeholder="输出目录（可选，如 D:/docs/输出，留空则用默认 data/output）"
            clearable
          />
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
        />
      </n-card>
    </n-space>

    <!-- 结构预览弹窗 -->
    <n-modal
      v-model:show="showStructurePreview"
      preset="card"
      title="结构预览（生成前确认）"
      style="width: 720px; max-height: 80vh"
      :mask-closable="true"
    >
      <div v-if="structurePreview" class="structure-preview">
        <n-alert :type="structurePreview.matched_total > 0 ? 'success' : 'warning'" :bordered="false">
          共 {{ structurePreview.wiki_page_count }} 页，{{ structurePreview.sections_total }} 个章节，匹配 {{ structurePreview.matched_total }} 页内容
        </n-alert>
        <n-divider style="margin: 12px 0" />
        <div v-for="(s, i) in structurePreview.sections" :key="i" class="section-row">
          <div class="section-title">
            {{ Number(i) + 1 }}. {{ s.title }}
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

    <!-- 补充添加页面弹窗（范围外 Wiki 页面） -->
    <n-modal
      v-model:show="showAddPages"
      preset="card"
      title="补充添加 Wiki 页面（范围外）"
      style="width: 600px; max-height: 70vh"
      :mask-closable="true"
    >
      <n-space vertical>
        <n-input
          v-model:value="addPageSearch"
          placeholder="搜索页面标题或 slug..."
          clearable
        />
        <n-select
          v-model:value="addPageSelected"
          multiple
          filterable
          :options="addPageOptions"
          placeholder="选择要补充添加的页面（不在自动召回范围内）"
          style="width: 100%"
          :max-tag-count="3"
        />
        <n-space justify="end">
          <n-button @click="showAddPages = false">取消</n-button>
          <n-button type="primary" @click="confirmAddPages(addPageSelected)">添加</n-button>
        </n-space>
      </n-space>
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

.page-list {
  max-height: 320px;
  overflow-y: auto;
  border: 1px solid var(--n-border-color);
  border-radius: 6px;
}

.page-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  cursor: pointer;
  border-bottom: 1px solid var(--n-divider-color);
  transition: background 0.15s;
}

.page-item:hover {
  background: var(--n-color-hover);
}

.page-item.selected {
  background: var(--n-color-target);
}

.page-title {
  flex: 1;
  font-size: 13px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.page-score {
  font-size: 11px;
  color: var(--n-text-color-3);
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
