#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
local_dir="$PWD/.clearml-local"
python="${PYTHON:-python3}"
venv_python="$local_dir/venv/bin/python"
compose=(docker compose -p "${project:-mlops-student}" -f compose.clearml.yaml)
services=(clearml-api clearml-web clearml-files clearml-elastic clearml-mongo clearml-redis)

require_space() {
    local available=$1 minimum=$2 disk=$3
    if [[ ! $available =~ ^[0-9]+$ ]] || (( available < minimum * 1048576 )); then
        printf '%s: доступно %s КиБ, требуется не менее %s ГиБ. Освободите место и повторите запуск.\n' "$disk" "${available:-неизвестно}" "$minimum" >&2
        return 1
    fi
}

setup_sdk() {
    local free
    free=$(docker compose -p "${project:-mlops-student}" -f compose.yaml run --rm -T --no-deps --entrypoint df baseline -Pk / | awk 'END {print $4}')
    require_space "$free" 30 Docker
    umask 077
    mkdir -p "$local_dir"
    if [[ ! -s "$local_dir/credentials" ]]; then
        "$python" -B -c 'from secrets import token_hex; print(token_hex(20), token_hex(32))' > "$local_dir/credentials"
    fi
    printf '{}\n' > "$local_dir/clearml.conf"
    "$python" -m venv "$local_dir/venv"
    "$venv_python" -m pip --disable-pip-version-check --no-cache-dir install \
        --only-binary=:all: -r clearml/requirements.lock
}

configure_sdk() {
    read -r CLEARML_API_ACCESS_KEY CLEARML_API_SECRET_KEY < "$local_dir/credentials"
    unset CLEARML_AUTH_TOKEN
    export CLEARML_API_ACCESS_KEY CLEARML_API_SECRET_KEY
    export CLEARML_CONFIG_FILE="$local_dir/clearml.conf"
    export CLEARML_CACHE_DIR="$local_dir/cache"
    export CLEARML_OFFLINE_MODE=0 CLEARML_NO_DEFAULT_SERVER=1
    export CLEARML_WEB_HOST=http://127.0.0.1:18781
    export CLEARML_API_HOST=http://127.0.0.1:18782
    export CLEARML_FILES_HOST=http://127.0.0.1:18783
}

launch() {
    local free
    free=$("${compose[@]}" run --rm -T --no-deps --entrypoint df clearml-elastic -Pk /usr/share/elasticsearch/data | awk 'END {print $4}')
    require_space "$free" 21 Elasticsearch
    "${compose[@]}" up -d --wait --wait-timeout 180 "$@" "${services[@]}"
    if ! timeout -k 5s 90s "$venv_python" -B clearml/probe.py; then
        echo 'ClearML не готов: проверьте свободное место и журналы clearml-elastic и clearml-api.' >&2
        return 1
    fi
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    case "${1:-}" in
        setup) setup_sdk ;;
        start) configure_sdk; launch ;;
        restart) configure_sdk; launch --force-recreate ;;
        run) shift; configure_sdk; export PATH="$local_dir/venv/bin:$PATH"; exec "${@:?Укажите команду}" ;;
        stop) "${compose[@]}" stop "${services[@]}" ;;
        *) echo 'bash scripts/clearml.sh {setup|start|restart|run команда ...|stop}' >&2; exit 2 ;;
    esac
fi
