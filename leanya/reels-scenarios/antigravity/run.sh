#!/usr/bin/env bash
set -euo pipefail

if ! command -v agy >/dev/null 2>&1; then
    printf '%s\n' 'Установите Antigravity CLI: https://antigravity.google/download' >&2
    exit 127
fi

prompt_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
prompt="$(<"$prompt_dir/PROMPT.txt")"
exec agy -p "$prompt" --output-format text --print-timeout 10m "$@"
