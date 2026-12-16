import MarkdownIt from 'markdown-it'
import texmath from 'markdown-it-texmath'
import katex from 'katex'
import createDOMPurify from 'dompurify'

const ALLOWED_TAGS = [
  'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
  'p', 'br', 'hr', 'strong', 'b', 'em', 'i', 'del', 's',
  'blockquote', 'pre', 'code',
  'ul', 'ol', 'li',
  'table', 'thead', 'tbody', 'tr', 'th', 'td',
  'a', 'div', 'span', 'eq', 'eqn', 'section',
  // KaTeX MathML accessibility & layout subset
  'math', 'semantics', 'mrow', 'mi', 'mo', 'mn', 'ms', 'mtext', 'mspace',
  'msup', 'msub', 'msubsup', 'mfrac', 'msqrt', 'mroot', 'mover', 'munder',
  'munderover', 'mtable', 'mtr', 'mtd', 'annotation',
]

const ALLOWED_ATTR = [
  'class', 'href', 'rel', 'target', 'aria-hidden', 'style',
  'encoding', 'mathvariant', 'stretchy', 'fence', 'separator',
  'accent', 'lspace', 'rspace', 'columnalign', 'rowalign',
  'columnspacing', 'rowspacing',
]

const UNSAFE_STYLE_RE = /(?:url\s*\(|expression\s*\(|@import|-moz-binding|behavior\s*:|javascript\s*:)/i
const SAFE_HTTP_URL_RE = /^https?:\/\//i

export function escapeHtml(text) {
  return String(text ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

export function isSafeHttpUrl(url) {
  const trimmed = String(url ?? '').trim()
  return SAFE_HTTP_URL_RE.test(trimmed)
}

export function isSafeInlineStyle(styleValue) {
  const val = String(styleValue ?? '')
  return val.length > 0 && !UNSAFE_STYLE_RE.test(val)
}

export function createMarkdownParser() {
  const md = new MarkdownIt({
    html: false,
    linkify: false,
    breaks: true,
    typographer: false,
  })

  // Disallow externally loaded images / tracking pixels
  md.disable(['image'])

  // Only allow explicit http(s) links
  md.validateLink = (url) => isSafeHttpUrl(url)

  md.renderer.rules.table_open = () => '<div class="table-scroll"><table>'
  md.renderer.rules.table_close = () => '</table></div>'

  const defaultLinkOpen = md.renderer.rules.link_open ||
    ((tokens, idx, options, env, self) => self.renderToken(tokens, idx, options))
  md.renderer.rules.link_open = (tokens, idx, options, env, self) => {
    const token = tokens[idx]
    token.attrSet('target', '_blank')
    token.attrSet('rel', 'noopener noreferrer')
    return defaultLinkOpen(tokens, idx, options, env, self)
  }

  md.use(texmath, {
    engine: katex,
    delimiters: ['dollars', 'brackets'],
    katexOptions: {
      throwOnError: false,
      strict: false,
      trust: false,
      maxExpand: 1000,
      maxSize: 10,
    },
  })

  // Allow display-math blocks (\[...\] and $$...$$) to interrupt paragraphs,
  // e.g. immediately after bold text or hard line breaks without a blank line.
  for (const rule of md.block.ruler.__rules__) {
    if (rule.name === 'math_block' || rule.name === 'math_block_eqno') {
      rule.alt = ['paragraph', 'reference', 'blockquote', 'list']
    }
  }
  md.block.ruler.__cache__ = null

  return md
}

const defaultMd = createMarkdownParser()

let cachedPurifier
function getDefaultPurifier() {
  if (cachedPurifier !== undefined) return cachedPurifier
  if (typeof window === 'undefined') {
    cachedPurifier = null
    return null
  }
  const purifier = createDOMPurify(window)
  if (!purifier || typeof purifier.sanitize !== 'function') {
    cachedPurifier = null
    return null
  }
  purifier.addHook('uponSanitizeAttribute', (node, data) => {
    if (data.attrName === 'style' && !isSafeInlineStyle(data.attrValue)) {
      data.keepAttr = false
    }
    if (node.tagName === 'A' && data.attrName === 'href' && !isSafeHttpUrl(data.attrValue)) {
      data.keepAttr = false
    }
  })
  purifier.addHook('afterSanitizeAttributes', (node) => {
    if (node.tagName === 'A') {
      if (node.hasAttribute('href')) {
        node.setAttribute('target', '_blank')
        node.setAttribute('rel', 'noopener noreferrer')
      }
    }
  })
  cachedPurifier = purifier
  return cachedPurifier
}

export const PURIFY_CONFIG = {
  ALLOWED_TAGS,
  ALLOWED_ATTR,
  ALLOW_DATA_ATTR: false,
  FORBID_TAGS: ['script', 'style', 'iframe', 'object', 'embed', 'form', 'input', 'textarea', 'select', 'button', 'img', 'svg'],
  FORBID_ATTR: ['onerror', 'onload', 'onclick', 'onmouseover', 'onfocus', 'onblur', 'srcdoc'],
}

export function renderMarkdown(source, { md = defaultMd, purifier = getDefaultPurifier() } = {}) {
  const raw = String(source ?? '')
  try {
    const rendered = md.render(raw)
    if (!purifier || typeof purifier.sanitize !== 'function') {
      return `<p class="plain-fallback">${escapeHtml(raw)}</p>`
    }
    const clean = purifier.sanitize(rendered, PURIFY_CONFIG)
    if (typeof clean !== 'string') {
      return `<p class="plain-fallback">${escapeHtml(raw)}</p>`
    }
    return clean
  } catch {
    return `<p class="plain-fallback">${escapeHtml(raw)}</p>`
  }
}
