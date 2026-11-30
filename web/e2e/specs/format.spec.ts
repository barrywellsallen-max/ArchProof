// 公开版纯函数测试：全部文字为虚构演示内容，不代表建筑规定。
import { expect, test } from '@playwright/test'
import { clauseParagraphs, codeLacksYear, pageLabel, figUrl } from '../../src/format'
const strip = (s: string) => s.replace(/\s+/g, '')
test('行末连接与条目分段', () => {
  const raw = '6.3.2示例物件分为青\n色和紫色。'
  expect(clauseParagraphs(raw)).toEqual(['6.3.2示例物件分为青色和紫色。'])
  const items = '4.2.2示例清单：\n1示例甲显示圆形。\n2示例乙显示方形，\n并附演示标记。\n3示例丙显示星形。'
  const p = clauseParagraphs(items)
  expect(p).toHaveLength(4)
  expect(p[2]).toBe('2示例乙显示方形，并附演示标记。')
  expect(strip(p.join(''))).toBe(strip(items))
})
test('行内连续条目编号', () => {
  const raw = '示例清单：1演示盒放青色卡片。2演示台放紫色卡片；演示纸上画圆圈。3演示箱放星形卡片。'
  const p = clauseParagraphs(raw)
  expect(p).toHaveLength(4)
  expect(p[2]).toContain('演示纸上画圆圈。')
  expect(strip(p.join(''))).toBe(strip(raw))
})
test('条目内仍可继续分段', () => {
  const p = clauseParagraphs('示例：\n1演示甲放蓝卡；\n2演示乙放紫卡；3演示丙放绿卡；4演示丁放白卡。')
  expect(p).toHaveLength(5)
  expect(p.slice(2).map(x => x[0])).toEqual(['2', '3', '4'])
})
test('数值与条文号不拆分', () => {
  const raw = '示例按第7.1.10条记录；2层展示架放置1.1m演示条。'
  expect(clauseParagraphs(raw)).toEqual([raw])
  expect(clauseParagraphs('')).toEqual([])
})
test('页码与图片地址', () => {
  expect(pageLabel('11,12')).toBe('PDF 第 11、12 页')
  expect(pageLabel('15')).toBe('PDF 第 15 页')
  expect(pageLabel('')).toBe('')
  expect(figUrl('sample/图表/demo.png')).toBe('/figures/sample/%E5%9B%BE%E8%A1%A8/demo.png')
})
test('字母后缀与注释编号', () => {
  const raw = '5.1.3A虚构场景以青色纸盒作为演示。'
  expect(clauseParagraphs(raw)).toEqual([raw])
  const withNotes = '5.5.29演示清单：\n1示例青色纸盒。\n注：1示例标签写甲。\n2示例标签写乙。\n2示例紫色纸盒。'
  expect(strip(clauseParagraphs(withNotes).join(''))).toBe(strip(withNotes))
})
test('规范编号年份识别', () => {
  expect(codeLacksYear('GB 50016-2014（2018 年版）')).toBe(false)
  expect(codeLacksYear('GB 50016-2014(2018年版)')).toBe(false)
  expect(codeLacksYear('GB 50016-2014')).toBe(false)
  expect(codeLacksYear('GB 50016')).toBe(true)
  expect(codeLacksYear('GB 50016（2018年版）')).toBe(true)
  expect(codeLacksYear('')).toBe(false)
})
