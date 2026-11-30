// 文件名显示：按字符正常换行，扩展名不拆开（不会出现“……剖面1.dw / g”）；悬停显示全名。
export function FileName({ name, testId }: { name: string; testId?: string }) {
  const m = /^(.*?)(\.[A-Za-z0-9]{1,5})$/.exec(name)
  return (
    <span className="fname" title={name} data-testid={testId}>
      {m ? <>{m[1]}<span className="fext">{m[2]}</span></> : name}
    </span>
  )
}
