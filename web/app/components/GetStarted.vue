<script setup lang="ts">
import type { LoginFlow, Setup } from '~/utils/types'
import { inline } from '~/utils/markdown'
import { codeTimeLeft, errorText } from '~/utils/text'

// The first steps of a new install, shown in Settings until they are done. Step 1 is the owner's own
// Twitch developer app and its login, since every Twitch check (live status, chat, adding a
// streamer) runs on it. The Client ID is pasted here and the login approved on Twitch, so nothing
// is typed on the server. Step 2 is the first streamers.
const props = defineProps<{ setup: Setup }>()
const emit = defineEmits<{ refresh: [] }>()

const twitchDone = computed(() => props.setup.app && props.setup.login)
const streamersDone = computed(() => props.setup.streamers > 0)
const doneCount = computed(() => Number(twitchDone.value) + Number(streamersDone.value))

// twitch.client_id in clips.toml wins; otherwise the owner pastes one (kept from the last login)
const fromConfig = computed(() => props.setup.client_id_source === 'config')
const clientId = ref(fromConfig.value ? '' : props.setup.client_id)
// Only the first value comes from Settings: after that this card asks the server itself, so an older
// Settings answer never hides a code that is waiting for approval.
const flow = ref<LoginFlow>(props.setup.login_flow)
const pending = computed(() => flow.value.state === 'pending')
// Twitch took the Client ID once it gave a code, so the app step is done from then on
const appDone = computed(() => props.setup.app || pending.value || flow.value.state === 'ok')
const starting = ref(false)
const startError = ref('')
const { copy } = useShare()

async function start() {
  startError.value = ''
  starting.value = true
  try {
    flow.value = await $fetch<LoginFlow>('/api/twitch/login', { method: 'POST', body: { action: 'start', client_id: clientId.value } })
  } catch (e) {
    startError.value = errorText(e)
  } finally {
    starting.value = false
  }
}

async function cancel() {
  try {
    flow.value = await $fetch<LoginFlow>('/api/twitch/login', { method: 'POST', body: { action: 'cancel' } })
  } catch {
    flow.value = { state: 'idle' }
  }
}

async function check() {
  try {
    flow.value = await $fetch<LoginFlow>('/api/twitch/login')
    if (flow.value.state === 'ok') emit('refresh')
  } catch {
    // a missed check; the next one tries again
  }
}

// While the code waits for approval, ask every 3 seconds. Once approved, Settings reloads and ticks
// the step off.
let timer: ReturnType<typeof setInterval> | undefined
watch(pending, (p) => {
  clearInterval(timer)
  timer = p ? setInterval(check, 3000) : undefined
}, { immediate: true })
onBeforeUnmount(() => clearInterval(timer))
</script>

<template>
  <section class="overflow-hidden rounded-xl border border-primary/40 bg-primary/5">
    <div class="flex items-center gap-2 border-b border-primary/20 px-4 py-3">
      <UIcon name="i-lucide-list-checks" class="size-4 text-primary" />
      <h2 class="flex-1 font-display text-sm font-bold tracking-wide uppercase">
        Get started
      </h2>
      <span class="text-xs text-muted">{{ doneCount }} of 2 done</span>
    </div>

    <ol class="divide-y divide-primary/15">
      <li class="flex gap-3 p-4">
        <span
          class="grid size-7 flex-none place-items-center rounded-full font-display text-sm font-extrabold"
          :class="twitchDone ? 'bg-success/15 text-success' : 'bg-primary text-inverted'"
        >
          <UIcon v-if="twitchDone" name="i-lucide-check" class="size-4" />
          <template v-else>1</template>
        </span>
        <div class="min-w-0 flex-1 space-y-3">
          <div>
            <p class="font-semibold">
              Log in to Twitch with your own app
            </p>
            <p class="text-sm text-muted">
              <template v-if="twitchDone">
                Done: the recorder is logged in to Twitch.
              </template>
              <template v-else>
                Use your own Twitch app and login to check who is live, read chat, and find streamers.
              </template>
            </p>
          </div>

          <ol v-if="!twitchDone" class="space-y-4 text-sm">
            <li class="flex gap-2.5">
              <UIcon :name="appDone ? 'i-lucide-circle-check' : 'i-lucide-circle'" class="mt-0.5 size-4 flex-none" :class="appDone ? 'text-success' : 'text-dimmed'" />
              <div class="min-w-0 flex-1 space-y-2">
                <details class="space-y-2">
                <summary class="cursor-pointer font-semibold">Need to register a Twitch app?</summary>
                <p class="mt-2">
                  <b>Register an app</b> in the Twitch developer console: Client Type <b>Public</b>, OAuth Redirect URL
                  <code class="rounded bg-elevated px-1 py-0.5 font-mono text-[0.85em]">https://localhost</code>
                  (the form needs one; it is not used). Copy its <b>Client ID</b>.
                </p>
                <UButton
                  v-if="!appDone"
                  to="https://dev.twitch.tv/console/apps"
                  target="_blank"
                  label="Open the Twitch console"
                  trailing-icon="i-lucide-external-link"
                  color="neutral"
                  variant="outline"
                  size="sm"
                />
                </details>
              </div>
            </li>
            <li class="flex gap-2.5">
              <UIcon :name="setup.login ? 'i-lucide-circle-check' : 'i-lucide-circle'" class="mt-0.5 size-4 flex-none" :class="setup.login ? 'text-success' : 'text-dimmed'" />
              <div class="min-w-0 flex-1 space-y-2">
                <template v-if="flow.state === 'ok'">
                  <p class="text-success">
                    Logged in as <b>{{ flow.user_login || 'your account' }}</b>.
                  </p>
                </template>

                <template v-else-if="pending">
                  <p>
                    <b>Approve on Twitch</b>: open Twitch, enter this code if it is not filled in already, and click <b>Authorize</b>.
                  </p>
                  <div class="flex items-center gap-1">
                    <span class="rounded-lg border border-default bg-default px-3 py-1 font-mono text-lg font-bold tracking-[0.2em]">{{ flow.user_code }}</span>
                    <UButton icon="i-lucide-copy" color="neutral" variant="ghost" size="sm" square aria-label="Copy the code" @click="copy(flow.user_code || '')" />
                  </div>
                  <div class="flex flex-wrap gap-2">
                    <UButton :to="flow.verification_uri" target="_blank" label="Open Twitch to approve" trailing-icon="i-lucide-external-link" size="sm" />
                    <UButton label="Cancel" color="neutral" variant="ghost" size="sm" @click="cancel" />
                  </div>
                  <p class="flex items-center gap-1.5 text-muted">
                    <UIcon name="i-lucide-loader-circle" class="size-4 flex-none animate-spin" />
                    Waiting for your approval. The code works for {{ codeTimeLeft(flow.expires_in) }} more.
                  </p>
                </template>

                <template v-else>
                  <p v-if="fromConfig">
                    <b>Log in</b> with the app set in
                    <code class="rounded bg-elevated px-1 py-0.5 font-mono text-[0.85em]">{{ setup.config_path }}</code>
                    (Client ID <code class="rounded bg-elevated px-1 py-0.5 font-mono text-[0.85em] break-all">{{ setup.client_id }}</code>).
                  </p>
                  <p v-else>
                    <b>Paste its Client ID</b> and log in. Twitch then shows a code to approve.
                  </p>
                  <form class="flex flex-wrap gap-2" @submit.prevent="start">
                    <UInput
                      v-if="!fromConfig"
                      v-model="clientId"
                      placeholder="Client ID"
                      icon="i-lucide-key-round"
                      class="min-w-0 flex-1 basis-56"
                      :ui="{ base: 'font-mono' }"
                      autocapitalize="none"
                      autocomplete="off"
                      :spellcheck="false"
                      aria-label="Client ID"
                    />
                    <UButton type="submit" icon="i-lucide-twitch" label="Log in with Twitch" :loading="starting" />
                  </form>
                  <p v-if="startError || flow.state === 'error'" class="text-xs text-error">
                    {{ startError || flow.error }}
                  </p>
                  <p v-else-if="setup.login_error" class="text-xs text-muted">
                    Last check: <MarkdownInline :parts="inline(setup.login_error)" />
                  </p>
                </template>
              </div>
            </li>
          </ol>
        </div>
      </li>

      <li class="flex gap-3 p-4">
        <span
          class="grid size-7 flex-none place-items-center rounded-full font-display text-sm font-extrabold"
          :class="streamersDone ? 'bg-success/15 text-success' : twitchDone ? 'bg-primary text-inverted' : 'bg-elevated text-muted'"
        >
          <UIcon v-if="streamersDone" name="i-lucide-check" class="size-4" />
          <template v-else>2</template>
        </span>
        <div class="min-w-0 flex-1 space-y-3">
          <div>
            <p class="font-semibold">
              Add the streamers to clip
            </p>
            <p class="text-sm text-muted">
              <template v-if="streamersDone">
                Done: {{ setup.streamers }} streamer{{ setup.streamers === 1 ? '' : 's' }} watched.
              </template>
              <template v-else>
                <template v-if="twitchDone">Choose streamers and the categories to record them in.</template>
                <template v-else>Connect Twitch first, then choose your streamers.</template>
              </template>
            </p>
          </div>
          <div v-if="!streamersDone && twitchDone" class="flex flex-wrap gap-2">
            <UButton :to="{ path: '/streamers', query: { add: '1' } }" icon="i-lucide-plus" label="Add a streamer" size="sm" :disabled="!twitchDone" />
            <UButton to="/scout" icon="i-lucide-telescope" label="Find streamers" color="neutral" variant="outline" size="sm" :disabled="!twitchDone" />
          </div>
        </div>
      </li>
    </ol>

    <p class="border-t border-primary/20 px-4 py-3 text-xs text-muted">
      With automation and recording on, an eligible live streamer starts recording automatically.
      Manage each stage under <a href="#automation" class="text-primary underline">Automation</a> below.
      Finished clips appear in <b>Posts</b>.
    </p>
  </section>
</template>
