import assert from 'node:assert/strict'
import test from 'node:test'
import {
  PURIFY_CONFIG,
  createMarkdownParser,
  isSafeHttpUrl,
  isSafeInlineStyle,
  renderMarkdown,
} from '../src/utils/renderMarkdown.js'

const identityPurifier = { sanitize: (html) => html }

test('renders headings, emphasis, lists, tables, and fenced code blocks', () => {
  const input = [
    '## Summary',
    '',
    'This has **bold** and *italic*.',
    '',
    '- Item 1',
    '- Item 2',
    '',
    '1. Step one',
    '2. Step two',
    '',
    '| Term | Meaning |',
    '| --- | --- |',
    '| V | Voltage |',
    '',
    '```python',
    'print("hello")',
    '```',
  ].join('\n')

  const html = renderMarkdown(input, { purifier: identityPurifier })
  assert.match(html, /<h2>Summary<\/h2>/)
  assert.match(html, /<strong>bold<\/strong>/)
  assert.match(html, /<em>italic<\/em>/)
  assert.match(html, /<ul>/)
  assert.match(html, /<ol>/)
  assert.match(html, /<div class="table-scroll"><table>/)
  assert.match(html, /<pre><code class="language-python">/)
})

test('renders inline and display mathematics with KaTeX HTML and MathML', () => {
  const html = renderMarkdown(
    'Dollar inline $V = IR$, bracket inline \\(2 \\times B\\) and \\(A + (2 \\times B)\\).\n\n' +
    '$$\nP = \\frac{V^2}{R}\n$$\n\n' +
    '\\[\nE = mc^2\n\\]',
    { purifier: identityPurifier },
  )
  assert.match(html, /class="katex"/)
  assert.match(html, /class="katex-display"/)
  assert.match(html, /<math/)
  assert.match(html, /<annotation encoding="application\/x-tex">2 \\times B<\/annotation>/)
  assert.doesNotMatch(html, /bracket inline \(2 \\times B\)/)
})

test('renders display math with and without preceding blank lines', () => {
  const withBlank = renderMarkdown(
    'Below is a simple mathematical evaluation of the expression\n\n\\[\ny = A + 2B\n\\]',
    { purifier: identityPurifier },
  )
  assert.match(withBlank, /class="katex-display"/)

  const exactFailing = renderMarkdown(
    '**Final Answer:**  \n\\[\ny = 7 + 2 \\times 4 = 15\n\\]',
    { purifier: identityPurifier },
  )
  assert.match(exactFailing, /<strong>Final Answer:<\/strong>/)
  assert.match(exactFailing, /class="katex-display"/)
  assert.match(exactFailing, /<annotation encoding="application\/x-tex">\s*y = 7 \+ 2 \\times 4 = 15\s*<\/annotation>/)

  const cases = [
    'Paragraph text\n\\[\na = 1\n\\]',
    'Paragraph text\n$$\nb = 2\n$$',
    '## Heading\n\\[\nc = 3\n\\]',
    '**Bold**  \n$$\nd = 4\n$$',
  ]
  for (const mdText of cases) {
    const out = renderMarkdown(mdText, { purifier: identityPurifier })
    assert.match(out, /class="katex-display"/, `Expected display math for: ${mdText}`)
  }
})

test('renders inline math inside Markdown tables', () => {
  const table = '| Expr | Bracket |\n| --- | --- |\n| $2 \\times 4 = 8$ | \\(A + (2 \\times B)\\) |'
  const html = renderMarkdown(table, { purifier: identityPurifier })
  assert.match(html, /<div class="table-scroll"><table>/)
  assert.match(html, /class="katex"/)
  assert.doesNotMatch(html, /<td>\(A \+ \(2 \\times B\)\)<\/td>/)
})

test('preserves ordinary parentheses, currency values, and escaped delimiters', () => {
  const html = renderMarkdown('Price is $5.00 or $10 (tax included) and escaped \\$5.', {
    purifier: identityPurifier,
  })
  assert.doesNotMatch(html, /class="katex"/)
  assert.match(html, /\$5\.00/)
  assert.match(html, /\(tax included\)/)
})

test('handles malformed LaTeX safely without throwing', () => {
  const html = renderMarkdown('Broken $\\frac{1}{$ and \\(\\frac{1}{\\)', { purifier: identityPurifier })
  assert.match(html, /katex-error|Broken/)
})

test('keeps dollar signs and LaTeX-like text literal inside inline code and fenced code blocks', () => {
  const html = renderMarkdown(
    'Use `$HOME` or `\\(2 \\times B\\)` and:\n\n```asm\nMOV AX, [1234h] ; $comment \\(not math\\)\n```',
    { purifier: identityPurifier },
  )
  assert.doesNotMatch(html, /class="katex"/)
  assert.match(html, /<code>\$HOME<\/code>/)
  assert.match(html, /<code>\\\(2 \\times B\\\)<\/code>/)
  assert.match(html, /MOV AX, \[1234h\]/)
})

test('escapes raw HTML, disables autolinks, and blocks external images', () => {
  const html = renderMarkdown(
    '<script>alert(1)</script><img src=x onerror=alert(1)> https://example.com ![pixel](https://evil.test/p.png)',
    { purifier: identityPurifier },
  )
  assert.doesNotMatch(html, /<script/i)
  assert.doesNotMatch(html, /<img/i)
  assert.doesNotMatch(html, /<a\b[^>]*onerror/i)
  assert.match(html, /&lt;img src=x onerror=alert\(1\)&gt;/)
  assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/)
})

test('blocks malicious and encoded link URLs while allowing explicit https links', () => {
  const parser = createMarkdownParser()
  const bad = parser.render('[x](javascript:alert(1)) [y](data:text/html,hi) [z](vbscript:msgbox(1))')
  assert.doesNotMatch(bad, /<a\b/i)

  const good = parser.render('[doc](https://example.org/lesson)')
  assert.match(good, /<a href="https:\/\/example\.org\/lesson" target="_blank" rel="noopener noreferrer">doc<\/a>/)

  assert.equal(isSafeHttpUrl('https://example.com'), true)
  assert.equal(isSafeHttpUrl('http://localhost:8000'), true)
  assert.equal(isSafeHttpUrl('javascript:alert(1)'), false)
  assert.equal(isSafeHttpUrl('&#106;avascript:alert(1)'), false)
  assert.equal(isSafeHttpUrl('data:text/html,<script>'), false)
})

test('disables unsafe KaTeX commands and bounds excessive macro expansion', () => {
  const htmlUrl = renderMarkdown('$\\href{javascript:alert(1)}{click} \\htmlClass{evil}{x}$', {
    purifier: identityPurifier,
  })
  assert.doesNotMatch(htmlUrl, /<a\b/i)
  assert.doesNotMatch(htmlUrl, /href="javascript:/i)
  assert.doesNotMatch(htmlUrl, /class="evil"/)

  const macroBomb = renderMarkdown('$\\def\\a{\\a\\a}\\a$', {
    purifier: identityPurifier,
  })
  assert.equal(typeof macroBomb, 'string')
  assert.ok(macroBomb.length > 0)
})

test('sanitization policy forbids dangerous tags/attrs and unsafe inline styles', () => {
  assert.ok(PURIFY_CONFIG.FORBID_TAGS.includes('script'))
  assert.ok(PURIFY_CONFIG.FORBID_TAGS.includes('iframe'))
  assert.ok(PURIFY_CONFIG.FORBID_TAGS.includes('object'))
  assert.ok(PURIFY_CONFIG.FORBID_TAGS.includes('embed'))
  assert.ok(PURIFY_CONFIG.FORBID_TAGS.includes('form'))
  assert.ok(PURIFY_CONFIG.FORBID_TAGS.includes('img'))
  assert.ok(PURIFY_CONFIG.FORBID_TAGS.includes('svg'))
  assert.ok(PURIFY_CONFIG.FORBID_ATTR.includes('onerror'))
  assert.ok(PURIFY_CONFIG.FORBID_ATTR.includes('onload'))
  assert.ok(PURIFY_CONFIG.FORBID_ATTR.includes('onclick'))
  assert.equal(PURIFY_CONFIG.ALLOW_DATA_ATTR, false)

  assert.equal(isSafeInlineStyle('top: -0.5em; margin-right: 0.05em;'), true)
  assert.equal(isSafeInlineStyle('background: url(https://evil.test/x)'), false)
  assert.equal(isSafeInlineStyle('width: expression(alert(1))'), false)
  assert.equal(isSafeInlineStyle('@import "evil.css"'), false)
})

test('falls back safely to escaped plain text if sanitizer is missing or throws', () => {
  const noPurifier = renderMarkdown('<b>Hello</b> & $x$', { purifier: null })
  assert.equal(noPurifier, '<p class="plain-fallback">&lt;b&gt;Hello&lt;/b&gt; &amp; $x$</p>')

  const throwingPurifier = { sanitize: () => { throw new Error('boom') } }
  const onError = renderMarkdown('<script>x</script>', { purifier: throwingPurifier })
  assert.equal(onError, '<p class="plain-fallback">&lt;script&gt;x&lt;/script&gt;</p>')
})
