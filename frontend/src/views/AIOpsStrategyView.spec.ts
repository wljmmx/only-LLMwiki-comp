import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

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

const mockFetch = vi.fn()
vi.stubGlobal('fetch', mockFetch)

import AIOpsStrategyView from '@/views/AIOpsStrategyView.vue'

describe('AIOpsStrategyView.vue', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    mockFetch.mockReset()
  })

  it('挂载后显示页面', async () => {
    mockFetch.mockResolvedValue({ ok: true, json: async () => ({}) })
    const wrapper = mount(AIOpsStrategyView, {
      global: { stubs: { PageHeader: true } },
    })
    await flushPromises()
    expect(wrapper.exists()).toBe(true)
  })

  it('loadStrategy 拉取 /api/v1/aiops/strategy', async () => {
    mockFetch.mockResolvedValue({ ok: true, json: async () => ({}) })
    mount(AIOpsStrategyView, {
      global: { stubs: { PageHeader: true } },
    })
    await flushPromises()
    expect(mockFetch).toHaveBeenCalledWith(
      '/api/v1/aiops/strategy',
      expect.objectContaining({ headers: expect.any(Object) }),
    )
  })
})
