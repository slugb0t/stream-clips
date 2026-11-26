// A small Markdown reader for the pilot reports: headings, paragraphs, bullet lists, pipe tables
// and fenced code, with **bold** and `code` inside. It returns plain data that a component renders,
// so no HTML from a file is ever put on the page.

export type Inline = { t: 'text' | 'bold' | 'code', s: string }
export type Block =
  | { type: 'heading', level: number, text: Inline[], id: string }
  | { type: 'p', text: Inline[] }
  | { type: 'list', items: Inline[][] }
  | { type: 'table', head: Inline[][], rows: Inline[][][], numeric: boolean[] }
  | { type: 'code', text: string, json?: unknown }

export function inline(s: string): Inline[] {
  const out: Inline[] = []
  const re = /`([^`]+)`|\*\*([^*]+)\*\*/g
  let last = 0
  for (const m of s.matchAll(re)) {
    if (m.index > last) out.push({ t: 'text', s: s.slice(last, m.index) })
    out.push(m[1] !== undefined ? { t: 'code', s: m[1] } : { t: 'bold', s: m[2] as string })
    last = m.index + m[0].length
  }
  if (last < s.length) out.push({ t: 'text', s: s.slice(last) })
  return out
}

function cells(line: string): string[] {
  return line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => c.trim())
}

const NUMBER = /^[-+]?\$?\d[\d.,]*\s*(%|h|s|GB|MB|x)?(\s*\/\s*[-+]?\d[\d.,]*\s*\w*)?$/

export function slug(s: string): string {
  return s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '')
}

export function parse(md: string): Block[] {
  const lines = md.replace(/\r\n/g, '\n').split('\n')
  const out: Block[] = []
  let para: string[] = []
  const flush = () => {
    if (para.length) out.push({ type: 'p', text: inline(para.join(' ')) })
    para = []
  }
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i] as string
    const fence = line.match(/^```/)
    if (fence) {
      flush()
      const body: string[] = []
      while (++i < lines.length && !(lines[i] as string).startsWith('```')) body.push(lines[i] as string)
      const text = body.join('\n')
      let json: unknown
      try {
        json = /^\s*[[{]/.test(text) ? JSON.parse(text) : undefined
      } catch {
        json = undefined
      }
      out.push(json === undefined ? { type: 'code', text } : { type: 'code', text, json })
      continue
    }
    const h = line.match(/^(#{1,4})\s+(.*)$/)
    if (h) {
      flush()
      out.push({ type: 'heading', level: (h[1] as string).length, text: inline(h[2] as string), id: slug(h[2] as string) })
      continue
    }
    if (/^\s*\|/.test(line) && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1] ?? '')) {
      flush()
      const head = cells(line)
      const rows: string[][] = []
      i += 2
      while (i < lines.length && /^\s*\|/.test(lines[i] as string)) rows.push(cells(lines[i++] as string))
      i--
      const numeric = head.map((_, c) => c > 0 && rows.length > 0 && rows.every(r => !r[c] || r[c] === '-' || NUMBER.test(r[c] as string)))
      out.push({ type: 'table', head: head.map(inline), rows: rows.map(r => r.map(inline)), numeric })
      continue
    }
    if (/^\s*[-*]\s+/.test(line)) {
      flush()
      const items: Inline[][] = []
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i] as string)) items.push(inline((lines[i++] as string).replace(/^\s*[-*]\s+/, '')))
      i--
      out.push({ type: 'list', items })
      continue
    }
    if (!line.trim()) {
      flush()
      continue
    }
    para.push(line.trim())
  }
  flush()
  return out
}
