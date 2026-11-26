<script setup lang="ts">
import { parse } from '~/utils/markdown'

// A pilot report in Markdown, drawn from plain data (see utils/markdown.ts). A fenced block that
// holds JSON shows as a foldable tree.
const props = defineProps<{ source: string }>()
const blocks = computed(() => parse(props.source))
const HEADING: Record<number, string> = {
  1: 'text-lg font-semibold',
  2: 'mt-5 border-b border-default pb-1 text-base font-semibold',
  3: 'mt-4 text-sm font-semibold',
  4: 'mt-3 text-sm font-medium text-muted'
}
</script>

<template>
  <div class="space-y-3 text-sm leading-relaxed">
    <template v-for="(b, i) in blocks" :key="i">
      <component :is="`h${b.level + 1}`" v-if="b.type === 'heading'" :id="b.id" :class="HEADING[b.level]">
        <MarkdownInline :parts="b.text" />
      </component>
      <p v-else-if="b.type === 'p'">
        <MarkdownInline :parts="b.text" />
      </p>
      <ul v-else-if="b.type === 'list'" class="list-disc space-y-1 ps-5 marker:text-dimmed">
        <li v-for="(it, j) in b.items" :key="j">
          <MarkdownInline :parts="it" />
        </li>
      </ul>
      <div v-else-if="b.type === 'table'" class="overflow-x-auto rounded-lg border border-default">
        <table class="w-full border-collapse text-xs">
          <thead class="bg-elevated">
            <tr>
              <th
                v-for="(c, j) in b.head"
                :key="j"
                class="whitespace-nowrap px-2 py-1.5 font-semibold"
                :class="[b.numeric[j] ? 'text-right' : 'text-left', j === 0 ? 'sticky left-0 bg-elevated' : '']"
              >
                <MarkdownInline :parts="c" />
              </th>
            </tr>
          </thead>
          <tbody class="divide-y divide-default">
            <tr v-for="(r, k) in b.rows" :key="k" class="hover:bg-elevated/50">
              <td
                v-for="(c, j) in r"
                :key="j"
                class="whitespace-nowrap px-2 py-1"
                :class="[b.numeric[j] ? 'text-right tabular-nums' : '', j === 0 ? 'sticky left-0 bg-default font-medium' : '']"
              >
                <MarkdownInline :parts="c" />
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else-if="b.type === 'code' && b.json !== undefined" class="rounded-lg border border-default p-2">
        <JsonView :value="b.json" :open-depth="2" :toolbar="false" />
      </div>
      <pre v-else-if="b.type === 'code'" class="overflow-x-auto rounded-lg bg-elevated p-2 font-mono text-xs">{{ b.text }}</pre>
    </template>
  </div>
</template>
