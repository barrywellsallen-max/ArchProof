$ErrorActionPreference = 'Continue'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
$running = $false
if (Get-Command docker -ErrorAction SilentlyContinue) {
    $ids = & docker compose ps --status running -q app 2>$null
    $running = $LASTEXITCODE -eq 0 -and [bool]$ids
}
$python = Join-Path (Get-Location) '.venv/Scripts/python.exe'
$local = Test-Path -LiteralPath $python
Write-Host '一键启动的本地版没有后台，不用建；Docker 版请先启动容器。'
$choice = ''
if ($running -and $local) {
    Write-Host '1 Docker 在线版；2 本机源码运行的在线版。两份数据互不相通。'
    $choice = Read-Host '请选择 1 / 2'
} elseif ($running) { $choice = '1' }
elseif ($local) {
    if ((Read-Host '使用本机源码运行的在线版？输入 2 确认') -eq '2') { $choice = '2' }
}
$rc = 2
if ($choice -eq '1') {
    $helpText = & docker compose exec -T app python scripts/admin.py --help 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0 -or $helpText -notmatch 'setup') {
        Write-Host '请先运行 docker compose up -d --build 更新后再试'
    } else {
        & docker compose exec app python scripts/admin.py setup
        $rc = $LASTEXITCODE
        if ($rc -eq 0) {
            $port = & docker compose port web 80 2>$null
            if ($LASTEXITCODE -eq 0 -and "$port" -match ':(\d+)\s*$') {
                Write-Host "浏览器打开 http://localhost:$($Matches[1])/admin（远程部署请换成服务器地址）"
            } else { Write-Host '浏览器打开 网站地址/admin' }
        }
    }
} elseif ($choice -eq '2') {
    & $python scripts/admin.py setup
    $rc = $LASTEXITCODE
} else { Write-Host '未执行注册。请先启动 Docker 在线版容器，或安装源码依赖建立 .venv 后再运行。' }
[void](Read-Host '按回车退出')
exit $rc