import { errorText } from '~/utils/text'

/** POSTs to the API as the owner; failures become a toast and return null. */
export function useApi() {
  const toast = useToast()

  async function post<T>(path: string, body: Record<string, unknown>): Promise<T | null> {
    try {
      return await $fetch<T>(path, { method: 'POST', body: { source: 'dorian', ...body } })
    } catch (e) {
      toast.add({ title: 'Not done', description: errorText(e), color: 'error', icon: 'i-lucide-circle-alert' })
      return null
    }
  }

  function done(message: string, icon = 'i-lucide-check') {
    toast.add({ title: message.charAt(0).toUpperCase() + message.slice(1), color: 'success', icon })
  }

  return { post, done }
}
