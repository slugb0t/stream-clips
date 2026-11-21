import { reactive } from 'vue'

type Color = 'primary' | 'secondary' | 'success' | 'info' | 'warning' | 'error' | 'neutral'
export interface ConfirmOptions { title: string, description?: string, confirmLabel?: string, color?: Color }

const state = reactive({
  open: false,
  opts: { title: '' } as ConfirmOptions,
  resolve: null as null | ((ok: boolean) => void)
})

/** Ask before something that cannot be undone; resolves true when confirmed. */
export function useConfirm() {
  return (opts: ConfirmOptions) => new Promise<boolean>((resolve) => {
    state.resolve?.(false)
    state.opts = opts
    state.resolve = resolve
    state.open = true
  })
}

export function useConfirmState() {
  return state
}
