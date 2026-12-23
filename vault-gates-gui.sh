#!/usr/bin/env bash
# Запуск vault_gates по клику на ярлык (.desktop): терминал, выбор флагов, пауза в конце.
set -euo pipefail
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
echo "  по умолчанию: JPEG XL — с потерями d=1, WebP — без потерь, Opus 128k, HEVC crf 24"
echo "  Enter   — обычный запуск (исходники удаляются после конвертации)"
echo "  --trash — исходники переносятся в !98_trash"
echo "  примеры: --dry-run | --keep-source | --lossless | --lossy -q 85 | --trash | --help"
read -r -p "флаги> " line || exit 0
rc=0
if [ -z "${line// /}" ]; then
    python3 -m vault_gates || rc=$?
else
    # Разбор строки как в shell (shlex): кавычки позволяют передать пути
    # с пробелами; обратное квотирование делает eval безопасным.
    if ! quoted=$(python3 -c 'import shlex, sys; print(" ".join(shlex.quote(a) for a in shlex.split(sys.argv[1])))' "$line"); then
        echo "Не удалось разобрать строку флагов: $line" >&2
        rc=2
    else
        eval "args=($quoted)"
        python3 -m vault_gates "${args[@]}" || rc=$?
    fi
fi
echo
echo "Код возврата: $rc"
read -n 1 -s -r -p "Нажмите любую клавишу для закрытия..." || true
echo
close_holding_terminal
exit "$rc"
