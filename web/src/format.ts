// 显示用的格式整理。只改空白与分段，不增删、不改写任何文字。
import type { OutlineGroup } from './types'

const CJK = '\\u3400-\\u9fff\\uff00-\\uffef\\u3000-\\u303f'
const ITEM_START = new RegExp(`^([0-9]{1,2})[${CJK}（(]`)
const ASCII_WORD = /[A-Za-z0-9]/

/** 把相邻两行连成一行：中文之间不加空格，英文 / 数字之间补一个空格。 */
function joinLines(a: string, b: string): string {
  const x = a.slice(-1)
  const y = b.slice(0, 1)
  return ASCII_WORD.test(x) && ASCII_WORD.test(y) ? `${a} ${b}` : a + b
}

/** 一段文字内部的"1……；2……；3……"按顺序拆成条目：必须从"：1"开始，后续编号依次递增，且紧跟在"；。"之后，才拆。 */
function splitInlineItems(text: string): string[] {
  const parts: string[] = []
  let from = 0
  let next = 2
  const lead = new RegExp(`^([0-9]{1,2})(?=[${CJK}（(])`).exec(text)       // 本段本身就是"2……；3……；4……"
  if (lead) {
    next = Number(lead[1]) + 1
  } else {
    const first = new RegExp(`[：:]\\s*1(?=[${CJK}（(])`).exec(text)
    if (!first) return [text]
    from = first.index + 1
    parts.push(text.slice(0, from))
  }
  for (let n = next; n < 30; n++) {
    const re = new RegExp(`[；;。]\\s*${n}(?=[${CJK}（(])`, 'g')
    re.lastIndex = from + 1
    const m = re.exec(text)
    if (!m) break
    parts.push(text.slice(from, m.index + 1))
    from = m.index + 1
  }
  parts.push(text.slice(from))
  return parts.map(s => s.trim()).filter(Boolean)
}

/**
 * 条文原文 → 段落列表。
 * 原文来自 PDF，行末换行不是真正的分段：只有下一行以"当前条目号 + 1"开头时才分段，其余换行连成一行。
 * 同一行内形如"规定：1……；2……"的条目也按编号顺序拆开，便于阅读。
 */
export function clauseParagraphs(text: string): string[] {
  const lines = (text || '').split('\n').map(s => s.trim()).filter(Boolean)
  const paras: string[] = []
  let last = 0
  for (const line of lines) {
    const m = ITEM_START.exec(line)
    if (paras.length && m && Number(m[1]) === last + 1 && last > 0) {
      paras.push(line)
      last = Number(m[1])
    } else if (paras.length && m && Number(m[1]) === 1 && /[：:]$/.test(paras[paras.length - 1])) {
      paras.push(line)
      last = 1
    } else if (paras.length) {
      paras[paras.length - 1] = joinLines(paras[paras.length - 1], line)
    } else {
      paras.push(line)
    }
  }
  return paras.flatMap(splitInlineItems)
}

/**
 * 规范编号是否形如“字母前缀 + 编号 + -年份”（如 GB 50096-2011、GB/T 50340-2016、JGJ 100-2015）。缺年份时只提示，不阻止保存。
 * 年份后可带版次说明（11/05）：“GB 50016-2014（2018 年版）”“GB 50016-2014(2018年版)”不算缺年份。
 */
export function codeLacksYear(code: string): boolean {
  const c = code.trim()
  return !!c && !/^[A-Za-z].*\d\s*[-—–－]\s*(?:19|20)\d{2}(?:\s*[（(]\s*(?:19|20)\d{2}\s*年\s*版\s*[）)])?$/.test(c)
}

export function pageLabel(page: string): string {
  const p = (page || '').trim()
  return p ? `PDF 第 ${p.replace(/\s*[,，]\s*/g, '、')} 页` : ''
}

export function figUrl(path: string): string {
  if (path.startsWith('/')) return path       // 个人库条文的截图已是完整地址（/api/library/docs/…），不加 /figures/ 前缀
  return '/figures/' + path.split('/').map(encodeURIComponent).join('/')
}

export function citeStatusLabel(status: string): string {
  return status === '现行有效' ? '现行' : status
}

/** "7 安全疏散与避难设施" → ["7", "安全疏散与避难设施"] */
export function splitNumbered(s: string): [string, string] {
  const m = /^(\S+)\s+(.*)$/.exec(s.trim())
  return m ? [m[1], m[2]] : ['', s]
}

export function groupOutline(groups: OutlineGroup[]) {
  const out: { code: string; name: string; chapters: OutlineGroup[] }[] = []
  for (const g of groups) {
    let s = out.find(x => x.code === g.standard_code)
    if (!s) out.push((s = { code: g.standard_code, name: g.standard_name, chapters: [] }))
    s.chapters.push(g)
  }
  return out
}

/** 目录点击后发送的消息：章节号 + 标题；目录涉及多本规范时加上规范名，避免章节号重名。 */
export function outlineMessage(item: string, std: { name: string }, multi: boolean): string {
  return multi ? `《${std.name}》${item}` : item
}

/** 阶段 2：日期显示（北京时间）。秒级时间戳 → "11/18" 或 "11/18 19:31"；取不到时返回空串 */
const TZ = 'Asia/Shanghai'
export function fmtMD(ts: number | null | undefined): string {
  if (!ts) return ''
  try { return new Date(ts * 1000).toLocaleDateString('zh-CN', { month: '2-digit', day: '2-digit', timeZone: TZ }) } catch { return '' }
}
export function fmtMDHM(ts: number | null | undefined): string {
  if (!ts) return ''
  try {
    const d = new Date(ts * 1000)
    const hm = d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: TZ })
    return `${fmtMD(ts)} ${hm}`
  } catch { return '' }
}

/** 阶段 6：规范时效相关的时间显示（北京时间 "11/19 06:00"）。接口给秒级时间戳或 ISO 字符串都认；认不出的字符串原样返回，没有值返回空串 */
export function fmtStamp(v: number | string | null | undefined): string {
  if (v == null || v === '') return ''
  if (typeof v === 'number') return fmtMDHM(v > 1e11 ? v / 1000 : v)
  const t = Date.parse(v)
  return Number.isNaN(t) ? v : fmtMDHM(t / 1000)
}

/** 项目信息字段的显示值：建筑高度（数字）补单位 m，其余原样。只用于界面显示，不改接口取值 */
export function fieldValue(field: string, v: string | number | null | undefined): string {
  if (v === null || v === undefined || v === '') return '—'
  return field === '建筑高度' && /^\d+(\.\d+)?$/.test(String(v)) ? `${v} m` : String(v)
}
