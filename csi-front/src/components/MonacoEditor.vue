<template>
    <textarea v-if="usePlainText" class="monaco-editor-container p-3 font-mono text-sm"
        :style="containerStyle" :value="modelValue" :readonly="readOnly" aria-label="纯文本编辑"
        @input="emit('update:modelValue', $event.target.value)" />
    <div v-else ref="editorContainer" class="monaco-editor-container" :style="containerStyle"></div>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount, watch } from 'vue'

const props = defineProps({
    modelValue: {
        type: String,
        default: ''
    },
    readOnly: {
        type: Boolean,
        default: false
    },
    language: {
        type: String,
        default: 'html'
    },
    minHeight: {
        type: Number,
        default: 600
    }
})

const containerStyle = computed(() => ({
    minHeight: `${props.minHeight}px`
}))

const emit = defineEmits(['update:modelValue', 'ready'])

const editorContainer = ref(null)
const usePlainText = ref(false)
let editor = null
let monaco = null

const formatDocument = async () => {
    if (editor) {
        const wasReadOnly = editor.getOptions().get(monaco.editor.EditorOption.readOnly)
        
        if (wasReadOnly) {
            editor.updateOptions({ readOnly: false })
        }
        
        await editor.getAction('editor.action.formatDocument').run()
        
        if (wasReadOnly) {
            editor.updateOptions({ readOnly: true })
        }
    }
}

onMounted(async () => {
    try {
        monaco = await import('@/utils/monaco.js')
    } catch {
        // 离线环境仍允许编辑表单，保留原有只读限制。
        usePlainText.value = true
        return
    }
    if (!editorContainer.value) return

    editor = monaco.editor.create(editorContainer.value, {
        value: props.modelValue || '',
        language: props.language,
        readOnly: props.readOnly,
        theme: 'vs',
        minimap: { enabled: false },
        fontSize: 14,
        wordWrap: 'on',
        automaticLayout: true,
        scrollBeyondLastLine: false
    })

    editor.onDidChangeModelContent(() => {
        const value = editor.getValue()
        emit('update:modelValue', value)
    })

    emit('ready')
})

onBeforeUnmount(() => {
    if (editor) {
        editor.dispose()
    }
})

watch(() => props.modelValue, (newValue) => {
    if (editor && editor.getValue() !== newValue) {
        editor.setValue(newValue || '')
    }
})

watch(() => props.readOnly, (newValue) => {
    if (editor) {
        editor.updateOptions({ readOnly: newValue })
    }
})

watch(() => props.language, (newValue) => {
    if (editor && monaco) {
        monaco.editor.setModelLanguage(editor.getModel(), newValue)
    }
})

const layout = () => {
    editor?.layout()
}

defineExpose({
    formatDocument,
    layout,
    getEditor: () => editor,
})
</script>

<style scoped>
.monaco-editor-container {
    width: 100%;
    border: 1px solid #e5e7eb;
    border-radius: 4px;
}
</style>
