# Выпуск и откат в Kubernetes

После [этапа 3](../README.md) повторите тот же запрос через Service. В Compose менялась запись в реестре. Здесь у каждой версии свой образ с моделью.

Запускайте команды из корня проекта на Linux x86_64. Нужны Docker, k3d 5.9.0, свободный порт 18786 и результаты этапа 3: `state/models/weekly.json`, `state/models/chosen.json`, `pilot-evidence/week3-release.json`.

## Подготовка образов

Скрипт использует отдельный экземпляр `kubectl` и отдельный файл настроек кластера.

```sh
mkdir -p state/k3d/bin
base=https://dl.k8s.io/release/v1.35.5/bin/linux/amd64
curl -fsSL "$base/kubectl" -o state/k3d/bin/kubectl
curl -fsSL "$base/kubectl.sha256" -o state/k3d/bin/kubectl.sha256
(cd state/k3d/bin && printf '%s  kubectl\n' "$(cat kubectl.sha256)" | sha256sum -c)
```

Если проверка прошла, сделайте файл исполняемым и соберите два образа:

```sh
chmod 755 state/k3d/bin/kubectl
python3 -B -m scripts.k3d_check build
```

## Проверка выпуска

Следующий блок создаёт временный кластер `mlops-bike-k3d` и удаляет его при выходе. Не используйте это имя для другого кластера.

```sh
(
set -eu
export KUBECONFIG="$PWD/state/k3d/kubeconfig.yaml"
cluster=mlops-bike-k3d
kubectl=state/k3d/bin/kubectl
image=rancher/k3s:v1.35.5-k3s1@sha256:2074403abe1bded11ef3dde09d457e13be8e0b64c218b1c4f8269b4565cfbc65
k3d cluster create "$cluster" --servers 1 --agents 0 \
  --no-lb --api-port 127.0.0.1:18786 --image "$image" --servers-memory 4g \
  --k3s-arg=--disable=traefik,servicelb,metrics-server,local-storage@server:0 \
  --kubeconfig-update-default=false --kubeconfig-switch-context=false --timeout 45s
trap 'k3d cluster delete "$cluster"' EXIT
(umask 077; k3d kubeconfig get "$cluster" > "$KUBECONFIG")
"$kubectl" wait --for=condition=Ready node --all --timeout=25s
"$kubectl" -n kube-system wait --for=create deployment/coredns --timeout=25s
"$kubectl" -n kube-system rollout status deployment/coredns --timeout=25s
k3d image import --mode direct -c "$cluster" \
  local/mlops-bike-k3d:weekly local/mlops-bike-k3d:chosen
python3 -B -m scripts.k3d_check run
)
```

В `pilot-evidence/k3d/release.json` сравните ответы через Service:

| Состояние | Прогноз |
|---|---:|
| Исходная версия | 651 |
| У новой версии неверный путь проверки готовности | 651 |
| Путь исправлен, новая версия отвечает | 562,554745 |
| Откат к первой ревизии | 651 |

При смене версии `/ready` и `/predict` могут попасть на разные экземпляры. [Скрипт проверки](../scripts/k3d_check.py) ждёт, пока оба ответа укажут на ожидаемую версию. Само завершение обновления Deployment этого не гарантирует.
