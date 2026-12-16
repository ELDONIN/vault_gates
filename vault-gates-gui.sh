#!/usr/bin/env bash
# Запуск vault_gates по клику на ярлык (.desktop): терминал, выбор флагов, пауза в конце.
set -u
cd "$(dirname "$(readlink -f "$0")")" || exit 2

# KDE запускает ярлык с Terminal=true как `konsole --hold -e <скрипт>`, поэтому
# после выхода скрипта окно остаётся открытым. Закрываем этот экземпляр терминала
# (только если он запущен с --hold/-hold именно для нашего скрипта).
close_holding_terminal() {
    local pid="${PPID:-}" cmd=""
    [ -n "$pid" ] && [ -r "/proc/$pid/cmdline" ] || return 0
    cmd="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)"
    case "$cmd" in
        *--hold*|*-hold*)
            case "$cmd" in
                *"$(basename "$0")"*) kill -TERM "$pid" 2>/dev/null || true ;;
            esac
            ;;
    esac
}

echo "vault_gates: обработка drop-box в $(pwd)"
echo "  Enter   — обычный запуск (исходники удаляются после конвертации)"
echo "  --trash — исходники переносятся в !98_trash"
echo "  примеры: --dry-run | --keep-source | --lossy -q 85 | --trash | --help"
read -r -p "флаги> " line || exit 0
if [ -z "${line// /}" ]; then
    python3 -m vault_gates
else
    read -r -a args <<< "$line"
    python3 -m vault_gates "${args[@]}"
fi
rc=$?
echo
echo "Код возврата: $rc"
read -n 1 -s -r -p "Нажмите любую клавишу для закрытия..."
echo
close_holding_terminal
exit "$rc"
