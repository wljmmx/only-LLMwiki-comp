<script setup lang="ts">
import { ref, computed } from 'vue'
import { useRouter } from 'vue-router'
import { searchKnowledge, askSearch } from '@/api/search'
import type { SearchResponse, SearchResult, SearchSuggestions, AskResponse } from '@/types/api'
import SearchBar from '@/components/search/SearchBar.vue'
import SearchResults from '@/components/search/SearchResults.vue'
import AppIcon from '@/components/common/AppIcon.vue'

const router = useRouter()
const query = ref('')
const loading = ref(false)
const searched = ref(false)
const results = ref<SearchResult[]>([])
const total = ref(0)
const suggestions = ref<SearchSuggestions | null>(null)

// P0-fix: 智能摘要（可选辅助，点击展开）——与 Wiki Q&A 区分：
// /search 主体是检索列表，/wiki-query 主体是多轮问答
const askLoading = ref(false)
const askResult = ref<AskResponse | null>(null)
const askError = ref('')
const showAskAnswer = ref(false)  // 默认折叠，用户点击"生成智能摘要"才展开

async function handleSearch() {
  if (!query.value.trim()) return
  loading.value = true
  searched.value = true
  suggestions.value = null
  askResult.value = null
  askError.value = ''
  showAskAnswer.value = false
  searchKnowledge(query.value.trim())
    .then((res: SearchResponse) => {
      results.value = res.results
      total.value = res.count
      suggestions.value = res.suggestions ?? null
    })
    .catch(() => {
      results.value = []
      total.value = 0
      suggestions.value = null
    })
    .finally(() => {
      loading.value = false
    })
}

/** P0-fix: 用户主动点击才生成智能摘要（避免与 Wiki Q&A 重复） */
async function handleAskAnswer() {
  if (askLoading.value || askResult.value) return
  askLoading.value = true
  showAskAnswer.value = true
  askSearch(query.value.trim())
    .then((res: AskResponse) => {
      askResult.value = res
    })
    .catch((e: any) => {
      askError.value = e?.response?.data?.detail || e?.message || '智能摘要失败'
    })
    .finally(() => {
      askLoading.value = false
    })
}

function searchWith(newQuery: string) {
  if (!newQuery.trim()) return
  query.value = newQuery.trim()
  handleSearch()
}

function goToDocuments() {
  router.push('/documents')
}

function handleResultClick(item: SearchResult): void {
  if (item.doc_id) {
    router.push({ path: '/documents', query: { doc_id: item.doc_id } })
    return
  }
  if (item.slug) {
    router.push({ path: '/wiki', query: { slug: item.slug } })
    return
  }
  router.push('/documents')
}

function handleSourceClick(slug: string) {
  router.push({ path: '/wiki', query: { slug } })
}
</script>

<template>
  <div class="search-view">
    <SearchBar
      v-model:query="query"
      :loading="loading"
      @search="handleSearch"
    />

    <!-- P0-fix: 智能摘要（可选辅助，默认折叠——与 Wiki Q&A 功能区分） -->
    <div v-if="searched && !askResult && !askLoading" class="ask-toggle">
      <NButton
        size="small"
        quaternary
        :disabled="askLoading"
        @click="handleAskAnswer"
      >
        <template #icon>
          <AppIcon name="wiki-query" :size="16" />
        </template>
        {{ askLoading ? '生成中…' : '生成智能摘要（LLM 总结）' }}
      </NButton>
    </div>

    <div v-if="showAskAnswer" class="ask-section">
      <div v-if="askLoading" class="ask-loading">
        <n-spin size="medium" />
        <span class="ask-loading-text">正在基于知识库生成智能摘要…</span>
      </div>

      <div v-else-if="askResult" class="ask-answer">
        <div class="ask-header">
          <AppIcon name="wiki-query" :size="18" />
          <span class="ask-title">智能摘要</span>
          <NButton
            size="tiny"
            quaternary
            class="ask-close"
            @click="showAskAnswer = false"
          >
            收起
          </NButton>
        </div>
        <div class="ask-body" v-html="askResult.answer"></div>
        <div v-if="askResult.sources.length" class="ask-sources">
          <div class="sources-label">来源引用（{{ askResult.source_count }}）</div>
          <div class="sources-list">
            <n-tag
              v-for="src in askResult.sources"
              :key="src.slug"
              size="small"
              :bordered="false"
              class="source-tag"
              @click="handleSourceClick(src.slug)"
            >
              {{ src.title }}
            </n-tag>
          </div>
        </div>
      </div>

      <n-alert v-else-if="askError" type="warning" :title="askError" :bordered="false" />
    </div>

    <!-- 主体：检索结果列表 -->
    <SearchResults
      :loading="loading"
      :searched="searched"
      :results="results"
      :total="total"
      :suggestions="suggestions"
      :query="query"
      @result-click="handleResultClick"
      @search-with="searchWith"
      @go-to-documents="goToDocuments"
    />
  </div>
</template>

<style scoped>
.search-view {
  max-width: 900px;
  margin: 0 auto;
}

/* P0-fix: 智能摘要开关（可选辅助） */
.ask-toggle {
  margin-bottom: 12px;
  display: flex;
  justify-content: flex-end;
}

/* 智能摘要区 */
.ask-section {
  margin-bottom: 20px;
}

.ask-loading {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 24px;
  background: var(--n-color, #fff);
  border: 1px solid var(--n-border-color, #e5e7eb);
  border-radius: 8px;
}

.ask-loading-text {
  color: var(--n-text-color-2, #6b7280);
  font-size: 14px;
}

.ask-answer {
  background: var(--n-color, #fff);
  border: 1px solid var(--n-border-color, #e5e7eb);
  border-left: 4px solid var(--n-primary-color, #2080f0);
  border-radius: 8px;
  padding: 20px;
}

.ask-header {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}

.ask-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--n-text-color-1, #1f2937);
}

.ask-close {
  margin-left: auto;
}

.ask-body {
  font-size: 14px;
  line-height: 1.8;
  color: var(--n-text-color-1, #1f2937);
  white-space: pre-wrap;
}

.ask-body :deep(h1),
.ask-body :deep(h2),
.ask-body :deep(h3) {
  margin: 12px 0 8px;
  font-weight: 600;
}

.ask-body :deep(ul),
.ask-body :deep(ol) {
  padding-left: 20px;
  margin: 8px 0;
}

.ask-body :deep(code) {
  background: var(--n-color-hover, #f3f4f6);
  padding: 2px 6px;
  border-radius: 4px;
  font-family: 'Consolas', monospace;
  font-size: 13px;
}

.ask-sources {
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid var(--n-divider-color, #e5e7eb);
}

.sources-label {
  font-size: 12px;
  color: var(--n-text-color-3, #9ca3af);
  margin-bottom: 8px;
}

.sources-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.source-tag {
  cursor: pointer;
  transition: opacity 0.15s;
}

.source-tag:hover {
  opacity: 0.8;
}
</style>
