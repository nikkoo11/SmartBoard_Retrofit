import { fileURLToPath } from 'node:url'
import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig(({ mode }) => {
  const backendDir = fileURLToPath(new URL('../backend/', import.meta.url))
  const limits = loadEnv(mode, backendDir, 'ASSISTANT_QUESTION_CHARS')
  const questionChars = Number(limits.ASSISTANT_QUESTION_CHARS ?? 1500)
  if (!Number.isInteger(questionChars) || questionChars < 1 || questionChars > 4000) {
    throw new Error('ASSISTANT_QUESTION_CHARS must be between 1 and 4000.')
  }
  return {
    plugins: [vue(), tailwindcss()],
    define: { __ASSISTANT_QUESTION_CHARS__: questionChars },
  }
})
