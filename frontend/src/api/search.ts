import api from './index'
import type { SearchResponse, SearchStats, AskResponse } from '@/types/api'

export function searchKnowledge(q: string, limit = 20) {
  return api
    .get<unknown, SearchResponse>('/search', { params: { q, limit } })
    .then((res) => ({
      ...res,
      // 后端返回 doc_id / combined_score，统一映射为前端 SearchResult 字段
      results: (res.results || []).map((r) => {
        const raw = r as unknown as Record<string, unknown>
        return {
          ...r,
          id: (raw.doc_id as string) || (raw.id as string) || '',
          score: (raw.combined_score as number) ?? (raw.score as number) ?? 0,
        }
      }),
    }))
}

export function askSearch(question: string) {
  // LLM 问答需 ~50-60s（本地 Ollama 推理），10 分钟超时兜底
  return api.post<unknown, AskResponse>('/search/ask', { question }, { timeout: 600000 })
}

export function getSearchStats() {
  return api.get<unknown, SearchStats>('/search/stats')
}
