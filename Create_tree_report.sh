#!/usr/bin/env bash
# Отчёт по дереву каталогов: <start_dir>/!00_ignore/tree_reports/tree_<дата>.txt.
# Внимание: start_dir — РОДИТЕЛЬСКИЙ каталог проекта (хранилище целиком),
# а не только vault_gates.
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

start_dir="$(cd "$script_dir/.." && pwd)"
report_dir="$start_dir/!00_ignore/tree_reports"
mkdir -p "$report_dir"
output_file="$report_dir/tree_$(date +%F).txt"

if ! command -v tree >/dev/null 2>&1; then
  echo "Ошибка: требуется утилита 'tree'. Установите её: sudo pacman -S tree" >&2
  exit 1
fi

dirs_count=$(find "$start_dir" -mindepth 1 -type d | wc -l)
files_count=$(find "$start_dir" -mindepth 1 -type f | wc -l)

# Общий размер: сумма st_size по файлам (без запуска du на каждый файл)
total_size_bytes=$(find "$start_dir" -mindepth 1 -type f -printf '%s\n' | awk '{sum += $1} END {print sum+0}')
total_size_gb=$(awk -v bytes="$total_size_bytes" 'BEGIN {printf "%.1f", bytes / 1073741824}')

{

  echo "${dirs_count} directories, ${files_count} files, ${total_size_gb} GB"
  echo ""

  tree -a -N --charset=utf-8 --noreport "$start_dir" | sed 's/\xc2\xa0/ /g'
} > "$output_file"

echo "Created: $output_file"
