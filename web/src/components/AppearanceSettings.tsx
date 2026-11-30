import { useRef, useState } from 'react'
import { getAppearance, setAppearance, saveAppearance } from '../appearance'
import type { Appearance } from '../types'

const palettes = [
  ['xuanzhi', '宣纸', '出版物纸面配黄铜色，保留为默认，老用户不受影响。', '#b68235'],
  ['qingzhuan', '青砖', '江南青砖的冷灰作底，强调色退成墨色。', '#485461'],
  ['tonglv', '铜绿', '清水混凝土的中性灰作底，铜板屋面氧化后的铜绿作强调。', '#327c7c'],
  ['zitan', '紫檀', '偏暖的米白纸面，紫檀木与旧书函套的绛色作强调。', '#8a4d65'],
] as const
export function AppearanceSettings() {
  const [value, update] = useState(getAppearance)
  const [error, setError] = useState('')
  const revision = useRef(0)
  const choose = (next: Appearance) => {
    const rev = ++revision.current
    update(next); setAppearance(next); setError('')
    void saveAppearance(next).catch(() => { if (revision.current === rev) setError('外观没有保存成功，下次登录可能恢复原样') })
  }
  return <section className="acc-sec" data-testid="appearance-settings">
    <h2>外观</h2><h3>配色</h3>
    <div className="appearance-options" role="group" aria-label="配色">
      {palettes.map(([palette, name, description, color]) => <button key={palette} className={'btn btn-secondary appearance-card' + (value.palette === palette ? ' btn-on' : '')} aria-pressed={value.palette === palette} onClick={() => choose({ ...value, palette })}>
        <span>{name}{value.palette === palette ? ' ✓' : ''}</span><small>{description}</small><span className="appearance-swatch" style={{ background: color }} />
      </button>)}
    </div>
    <h3>明暗</h3><div role="group" aria-label="明暗" style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
      {([['light', '日间'], ['dark', '夜间'], ['system', '跟随系统']] as const).map(([mode, name]) => <button key={mode} className={'btn btn-secondary' + (value.mode === mode ? ' btn-on' : '')} aria-pressed={value.mode === mode} onClick={() => choose({ ...value, mode })}>{name}</button>)}
    </div>
    {error && <p role="alert" className="err">{error}</p>}
    <p className="small muted">图纸画布、批注颜色和导出文件不随外观变化。</p>
  </section>
}
