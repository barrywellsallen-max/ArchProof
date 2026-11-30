// 已收录规范的本数：一律来自 GET /api/standards（App 登录后取一次），界面上不写死数字（11/05，新增 D13 后由 12 本变为 13 本）。
// 还没取到时为 0，各处显示不带数字的写法。
let count = 0

export function setStandardsCount(n: number) {
  count = n
}

export function standardsCount(): number {
  return count
}

/** "当前版本仅收录 N 本规范" ；本数未知时为"当前版本收录的规范有限"。 */
export function collectedPhrase(n: number = count): string {
  return n > 0 ? `当前版本仅收录 ${n} 本规范` : '当前版本收录的规范有限'
}
