import { useLocalStorage } from '@vueuse/core'

export type PostView = 'grid' | 'feed'
export type PostViewPreference = PostView | 'auto'

export function usePostView() {
  const preference = useLocalStorage<PostViewPreference>('clips.post-view', 'auto')
  function preferred(): PostView {
    if (preference.value === 'grid' || preference.value === 'feed') return preference.value
    return import.meta.client && window.matchMedia('(max-width: 1023px)').matches ? 'feed' : 'grid'
  }
  return { preference, preferred }
}
