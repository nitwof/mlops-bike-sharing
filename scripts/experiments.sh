#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

project=mlops-bike-pilot
source scripts/clearml.sh

start_stack() {
    launch
    "$venv_python" -B -m bike.experiments health before
}

restart_stack() {
    local before_api after_api
    before_api=$("${compose[@]}" ps -q clearml-api)
    if [[ -z "$before_api" ]]; then
        printf '%s\n' 'Start and track both runs before attempting recovery.' >&2
        exit 1
    fi
    launch --force-recreate
    after_api=$("${compose[@]}" ps -q clearml-api)
    "$venv_python" -B -m bike.experiments health after
    printf '%s %s\n' "$before_api" "$after_api" > "$local_dir/api-restart"
}

readback() {
    local before_api after_api
    read -r before_api after_api < "$local_dir/api-restart"
    "$venv_python" -B -m bike.experiments recover "$before_api" "$after_api"
}

case "${1:-}" in
    setup)
        setup_sdk
        ;;
    start)
        configure_sdk
        start_stack
        ;;
    track)
        configure_sdk
        "$venv_python" -B -m bike.experiments train
        ;;
    train)
        configure_sdk
        start_stack
        "$venv_python" -B -m bike.experiments train
        ;;
    restart)
        configure_sdk
        restart_stack
        ;;
    readback)
        configure_sdk
        readback
        ;;
    recover)
        configure_sdk
        restart_stack
        readback
        ;;
    reproduce)
        shift
        "$python" -B -m bike.experiments reproduce "$@"
        ;;
    stop)
        "${compose[@]}" stop "${services[@]}"
        ;;
    *)
        printf '%s\n' 'Usage: bash scripts/experiments.sh {setup|start|track|train|restart|readback|recover|reproduce [comparison.json]|stop}' >&2
        exit 2
        ;;
esac
