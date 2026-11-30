// 登录标记：只存在当前标签页的 sessionStorage 里。
// 新打开页面（新标签页、关闭后重开、浏览器重启）没有标记，一律先作废旧凭证并显示邀请码页面；同一标签页内刷新有标记，不需要重输。
// sessionStorage 读写失败时按"没有标记"处理。
const KEY = 'jz.auth'

export function hasAuthMark(): boolean {
  try { return sessionStorage.getItem(KEY) === '1' } catch { return false }
}
export function setAuthMark() {
  try { sessionStorage.setItem(KEY, '1') } catch { /* 写不了就当没有标记：刷新后需要重新输入 */ }
}
export function clearAuthMark() {
  try { sessionStorage.removeItem(KEY) } catch { /* ignore */ }
}
