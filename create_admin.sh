#!/usr/bin/env bash
cd -- "$(dirname -- "$0")" || exit 2
running=''
if command -v docker >/dev/null 2>&1; then
  running=$(docker compose ps --status running -q app 2>/dev/null) || running=''
fi
local_python=''
[[ -x .venv/bin/python ]] && local_python='.venv/bin/python'
echo '一键启动的本地版没有后台，不用建；Docker 版请先启动容器。'
choice=''
if [[ -n $running && -n $local_python ]]; then
  echo '1 Docker 在线版；2 本机源码运行的在线版。两份数据互不相通。'
  read -r -p '请选择 1 / 2：' choice
elif [[ -n $running ]]; then
  choice=1
elif [[ -n $local_python ]]; then
  read -r -p '使用本机源码运行的在线版？输入 2 确认：' choice
fi
rc=2
if [[ $choice == 1 ]]; then
  help_text=$(docker compose exec -T app python scripts/admin.py --help 2>&1)
  if [[ $? != 0 || $help_text != *setup* ]]; then
    echo '请先运行 docker compose up -d --build 更新后再试'
  else
    docker compose exec app python scripts/admin.py setup
    rc=$?
    if [[ $rc == 0 ]]; then
      port=$(docker compose port web 80 2>/dev/null)
      if [[ $port =~ :([0-9]+)$ ]]; then
        echo "浏览器打开 http://localhost:${BASH_REMATCH[1]}/admin（远程部署请换成服务器地址）"
      else
        echo '浏览器打开 网站地址/admin'
      fi
    fi
  fi
elif [[ $choice == 2 && -n $local_python ]]; then
  "$local_python" scripts/admin.py setup
  rc=$?
else
  echo '未执行注册。请先启动 Docker 在线版容器，或安装源码依赖建立 .venv 后再运行。'
fi
read -r -p '按回车退出' _
exit "$rc"
