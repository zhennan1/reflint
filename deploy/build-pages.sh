#!/bin/bash
# 生成 GitHub Pages 用的静态前端：deploy/build-pages.sh <后端地址> <输出目录>
set -euo pipefail
api="${1:?缺少后端地址，例如 https://reflint.example.com}"
out="${2:?缺少输出目录}"
[[ "$api" =~ ^https?://[A-Za-z0-9.:-]+$ ]] || { echo "后端地址只写协议和域名，不带路径" >&2; exit 1; }
src="$(dirname "$0")/../src/reflint/static"
mkdir -p "$out/static"
cp "$src/index.html" "$out/"
cp "$src/workbench.css" "$src/workbench.js" "$out/static/"
printf '// 后端地址，由 deploy/build-pages.sh 写入\nwindow.REFLINT_API = "%s";\n' "$api" > "$out/static/config.js"
touch "$out/.nojekyll"
