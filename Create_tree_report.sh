#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

start_dir="$(cd "$script_dir/.." && pwd)"
report_dir="$script_dir"
mkdir -p "$report_dir"
output_file="$report_dir/tree_$(date +%F).txt"

if ! command -v tree >/dev/null 2>&1; then
  echo "Ошибка: требуется утилита 'tree'. Установите её, например: sudo apt install tree" >&2
  exit 1
fi

dirs_count=$(find "$start_dir" -mindepth 1 -type d | wc -l)
files_count=$(find "$start_dir" -mindepth 1 -type f | wc -l)

# Вычисляем общий размер в байтах, затем переводим в гигабайты через awk
total_size_bytes=$(find "$start_dir" -mindepth 1 -type f -exec du -b {} + | awk '{sum += $1} END {print sum+0}')
total_size_gb=$(awk "BEGIN {printf \"%.1f\", $total_size_bytes / 1073741824}")

{

  echo "${dirs_count} directories, ${files_count} files, ${total_size_gb} GB"
  echo ""

  tree -a -N --charset=utf-8 --noreport "$start_dir" | sed 's/\xc2\xa0/ /g'
} > "$output_file"

echo "Created: $output_file"
