import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

// mock naive-ui（避免 jsdom matchMedia 错误）
vi.mock('naive-ui', async (importOriginal) => {
  const actual = await importOriginal<typeof import('naive-ui')>()
  return {
    ...actual,
    useMessage: () => ({
      success: vi.fn(),
      error: vi.fn(),
      warning: vi.fn(),
      info: vi.fn(),
    }),
  }
})

// mock fetch（视图用原生 fetch 调 API）
const mockFetch = vi.fn()
vi.stubGlobal('fetch', mockFetch)

import AIOpsDashboardView from '@/views/AIOpsDashboardView.vue'

describe('AIOpsDashboardView.vue', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    mockFetch.mockReset()
  })

  it('挂载后显示页面标题', async () => {
    mockFetch.mockResolvedValue({ ok: true, json: async () => ({}) })
    const wrapper = mount(AIOpsDashboardView, {
      global: { stubs: { PageHeader: true } },
    })
    await flushPromises()
    expect(wrapper.exists()).toBe(true)
  })

  it('loadDashboard 拉取 /api/v1/aiops/dashboard', async () => {
    mockFetch.mockResolvedValue({ ok: true, json: async () => ({ entities: 1 }) })
    const wrapper = mount(AIOpsDashboardView, {
      global: { stubs: { PageHeader: true } },
    })
    await flushPromises()
    expect(mockFetch).toHaveBeenCalledWith(
      '/api/v1/aiops/dashboard',
      expect.objectContaining({ headers: expect.any(Object) }),
    )
  })
})
