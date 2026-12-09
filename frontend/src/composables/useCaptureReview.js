import { reactive } from 'vue'

export function useCaptureReview(updateCapture, onSaved) {
  const drafts = reactive({})
  const dirty = reactive({})
  const persisted = new Map()
  const saving = new Map()

  function sync(capture) {
    const text = capture.extracted_text ?? ''
    persisted.set(capture.id, text)
    if (!dirty[capture.id] && !saving.has(capture.id)) drafts[capture.id] = text
  }

  function edit(capture, value) {
    const id = capture.id
    if (value === drafts[id]) return
    drafts[id] = value
    dirty[id] = saving.has(id) || value !== persisted.get(id) || (value === '' && !capture.text_reviewed)
  }

  async function save(capture, resolveFailure = false) {
    const id = capture.id
    if (saving.has(id)) return saving.get(id)
    if (!dirty[id] && !resolveFailure) return
    const pending = updateCapture(id, { extracted_text: drafts[id] }).then(saved => {
      persisted.set(id, saved.extracted_text)
      dirty[id] = drafts[id] !== saved.extracted_text
      onSaved(saved)
    }).finally(() => saving.delete(id))
    saving.set(id, pending)
    return pending
  }

  async function preparePdf(loadAll) {
    await Promise.all([...saving.values()])
    const captures = await loadAll()
    for (const c of captures) {
      if (dirty[c.id]) await save(c)
    }
    if (captures.some(c => dirty[c.id])) throw new Error('Newer edits still need saving.')
  }

  return { drafts, dirty, sync, edit, save, preparePdf }
}
