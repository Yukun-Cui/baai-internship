#!/usr/bin/env bash
set -euo pipefail

# ===== 配置：需要保留的文件/目录名前缀 =====
KEEP_PREFIXES=(
  "vscode"
  "devcontainers"
  "mcp"
  "pip"
  "tmux"
)

TARGET_DIR="/tmp"

TARGET_DIR="$(cd -- "$TARGET_DIR" && pwd -P)"

if (( ${#KEEP_PREFIXES[@]} == 0 )); then
  echo "警告: KEEP_PREFIXES 为空，将删除目标目录下所有直接子项。"
fi

should_keep() {
  local name="$1"
  local p
  for p in "${KEEP_PREFIXES[@]}"; do
    [[ "$name" == "$p"* ]] && return 0
  done
  return 1
}

echo "目标目录: $TARGET_DIR"
printf '保留前缀:'
for p in "${KEEP_PREFIXES[@]}"; do
  printf ' %q' "$p"
done
echo

find "$TARGET_DIR" -mindepth 1 -maxdepth 1 -print0 |
while IFS= read -r -d '' item; do
  name="$(basename -- "$item")"

  if should_keep "$name"; then
    printf '[保留] %s\n' "$item"
    continue
  fi

  printf '[删除] %s\n' "$item"
  rm -rf -- "$item"
done