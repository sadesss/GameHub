#!/bin/sh
# Запускать на хосте из каталога задания после сборки jar.
set -eu
cd "$(dirname "$0")"

case "${1:-}" in
    eos) guarantee=exactly_once ;;
    alos) guarantee=at_least_once ;;
    *) echo 'Использование: ./run-experiment.sh eos|alos' >&2; exit 2 ;;
esac
prefix=$1
out="results/$prefix"
test -f streams-app/target/transfers-streams.jar
mkdir -p "$out"

docker compose --profile flink --profile streams down -v
docker compose up -d
docker compose run --rm tools create-topics.sh "$prefix" > "$out/create-topics.log" 2>&1
OUTPUT_PREFIX=$prefix GUARANTEE=$guarantee docker compose --profile streams up -d streams
trap 'docker compose logs --no-color --timestamps streams > "$out/streams.log" 2>&1' EXIT

event() {
    printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" | tee -a "$out/failures.txt"
}

group() {
    docker compose run --rm tools -c "kafka-consumer-groups.sh --bootstrap-server \$BS --describe --group transfers-$prefix"
}

# Дождаться назначения всех задач обоим экземплярам перед началом отправки.
attempt=0
until [ "$(docker compose logs --no-color streams | grep -c 'Состояние приложения: REBALANCING -> RUNNING' || true)" -ge 2 ]; do
    attempt=$((attempt + 1))
    [ "$attempt" -lt 90 ] || exit 1
    sleep 2
done

docker compose exec -T --index 1 streams java -jar target/transfers-streams.jar --describe > "$out/topology.txt"
: > "$out/failures.txt"
event 'docker compose run --rm tools generate.sh'
docker compose run --rm tools generate.sh > "$out/generate.log" 2>&1 &
generator=$!

wait_progress() {
    attempt=0
    until grep -q "отправлено $1 из 8949" "$out/generate.log"; do
        kill -0 "$generator" 2>/dev/null || exit 1
        attempt=$((attempt + 1))
        [ "$attempt" -lt 180 ] || exit 1
        sleep 1
    done
}

crash() {
    event "docker kill $1 (отправлено не менее $2 записей)"
    docker kill "$1"
    sleep 20
    event "docker start $1"
    docker start "$1"
}

wait_progress 1000
crash hw-transfers-streams-1 1000
wait_progress 4000
crash hw-transfers-streams-2 4000
wait "$generator"
event 'Поставщик закончил отправку'
grep 'в топике transfers записей: 8949' "$out/generate.log"

# Проверить входные и внутренние партиции: все 8949 входных записей
# зафиксированы и отставание группы по каждой партиции равно нулю.
attempt=0
while true; do
    group > "$out/group.txt" 2>&1 || true
    if awk -v group="transfers-$prefix" '
        $1 == group && $3 ~ /^[0-9]+$/ {
            partitions++
            if ($6 != "0") pending++
            if ($2 == "transfers") { input++; records += $4 }
        }
        END { exit !(partitions == 12 && input == 6 && records == 8949 && pending == 0) }
    ' "$out/group.txt"; then
        break
    fi
    attempt=$((attempt + 1))
    [ "$attempt" -lt 60 ] || exit 1
    sleep 3
done
event 'Lag равен 0 по всем партициям группы'

docker compose run --rm tools -c "kafka-topics.sh --bootstrap-server \$BS --describe --topic 'transfers-$prefix-.*'" > "$out/internal-topics.txt"

status=0
docker compose run --rm tools check.sh "$prefix" || status=$?
event "check.sh завершился с кодом $status"
exit "$status"
