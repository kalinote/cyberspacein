<template>
  <div
    v-if="html"
    class="markdown-body wiki-markdown"
    :class="customClass"
    v-html="html"
  />
</template>

<script setup>
import { computed, inject } from 'vue'
import { bindHtml } from '@/utils/managedMedia'
import { linkifyWikiCitations } from '@/utils/wikiContent'
import { renderMarkdown } from '@/utils/markdown'
import 'katex/dist/katex.min.css'
import 'highlight.js/styles/github.css'
import '@/assets/css/markdown.css'

const files = inject('wikiFileView', null)
const props = defineProps({
  filePath: String,
  content: {
    type: String,
    default: '',
  },
  customClass: {
    type: String,
    default: '',
  },
})

const html = computed(() => {
  const markup = renderMarkdown(linkifyWikiCitations(props.content), {
    sanitize: true,
    breaks: false,
    allowHtml: true,
  })
  return files && props.filePath
    ? bindHtml(markup, files.mapping.value, files.record.value, { wiki: props.filePath })
    : markup
})
</script>
