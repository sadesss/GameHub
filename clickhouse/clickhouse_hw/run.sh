#!/usr/bin/env bash
set -Eeuo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE/.."

if [[ ! -f compose.yaml && ! -f compose.yml ]]; then
  echo 'Папка clickhouse_hw должна лежать внутри папки стенда рядом с compose.yaml.' >&2
  exit 1
fi

OUT="$HERE/results"
mkdir -p "$OUT"

client() {
  local arg
  for arg in "$@"; do
    if [[ "$arg" == --query ]]; then
      docker compose exec -T clickhouse clickhouse-client \
        --user student --password takt "$@" </dev/null
      return
    fi
  done

  docker compose exec -T clickhouse clickhouse-client \
    --user student --password takt "$@"
}

trap 'echo "Ошибка на строке $LINENO. Сохранены уже полученные результаты в $OUT." >&2' ERR

client --query "SELECT version() AS version,
  count() AS events,
  min(ended_at) AS first_event,
  max(ended_at) AS last_event
  FROM takt.listening_events" \
  --format TSVWithNames | tee "$OUT/source.tsv"

count=$(client --query "SELECT count()
  FROM takt.listening_events
  WHERE ended_at >= toDateTime('2026-10-13 00:00:00', 'UTC')
    AND ended_at < toDateTime('2026-10-27 00:00:00', 'UTC')")

all_count=$(client --query 'SELECT count() FROM takt.listening_events')

if [[ "$count" != 10000000 || "$all_count" != 10000000 ]]; then
  echo 'Неверное количество исходных событий. Остановка без изменения источника.' >&2
  exit 1
fi

run_step() {
  local name="$1" sql="$2" dir="$3"
  local dest id metrics attempt

  [[ -n "$name" ]] || return 0

  dest="$dir/$name.tsv"

  printf '\n>>> %s / %s\n' "$(basename "$dir")" "$name"

  if [[ "$name" == metric_* ]]; then

    id="hw2_${name}_$(date +%s)_$$_${RANDOM}"
    printf '%s\n' "$id" > "$dir/$name.query_id.txt"

    client --query_id "$id" \
      --log_queries=1 \
      --format TSVWithNames \
      --query "$sql" | tee "$dest"

    metrics=''

    for attempt in 1 2 3 4 5; do
      client --query 'SYSTEM FLUSH LOGS' >/dev/null

      metrics=$(client --format TSV --query "
        SELECT read_rows, read_bytes
        FROM system.query_log
        WHERE query_id = '$id'
          AND type = 'QueryFinish'
        ORDER BY event_time_microseconds DESC
        LIMIT 1")

      [[ -z "$metrics" ]] || break

      sleep 1
    done

    if [[ -z "$metrics" ]]; then
      echo "Нет записи QueryFinish для $id" >&2
      return 1
    fi

    printf 'read_rows\tread_bytes\n%s\n' "$metrics" \
      | tee "$dir/$name.read.tsv"

  else

    printf '%s\n' "$sql" \
      | client --multiquery --format TSVWithNames \
      | tee "$dest"

  fi

  if [[ "$name" == explain_* && ! -s "$dest" ]]; then
    echo "Пустой план EXPLAIN: $name" >&2
    return 1
  fi

  case "$(basename "$dir")/$name" in

    02_order_by/02_parts)
      awk -F '\t' '
        NR>1 {
          if ($2!=1 || $3!=10000000) bad=1
          n++
        }
        END {exit !(n==2 && !bad)}
      ' "$dest"
      ;;

    03_codecs/02_data_check)
      awk -F '\t' '
        NR>1 {
          if ($2!=500000 || $3!=500000 || $4!=0 || $5!=499999 || $6!=0)
            bad=1
          n++
        }
        END {exit !(n==2 && !bad)}
      ' "$dest"
      ;;

    03_codecs/03_parts)
      awk -F '\t' '
        NR>1 {
          if ($2!="Wide" || $3!=1 || $4!=500000) bad=1
          n++
        }
        END {exit !(n==2 && !bad)}
      ' "$dest"
      ;;

    04_mv/02_source_count_before)
      [[ "$(tail -n 1 "$dest")" == 10000000 ]]
      ;;

    04_mv/04_empty_target)
      [[ "$(tail -n 1 "$dest")" == 0 ]]
      ;;

    04_mv/*_control_*)
      awk 'NR>1 && NF {bad=1} END {exit bad}' "$dest"
      ;;

    04_mv/15_source_count_after)
      [[ "$(tail -n 1 "$dest")" == 10000008 ]]
      ;;

  esac
}

run_task() {
  local task="$1"
  local dir name='' sql='' line

  dir="$OUT/$task"

  # Сохраняем предыдущие результаты при повторном запуске
  if [[ -d "$dir" ]]; then
    mv "$dir" "$dir.previous.$(date +%Y%m%d_%H%M%S).$$"
  fi

  mkdir -p "$dir"

  # Читаем SQL через отдельный файловый дескриптор
  while IFS= read -r -u 3 line || [[ -n "$line" ]]; do

    if [[ "$line" == '-- @step '* ]]; then
      run_step "$name" "$sql" "$dir" 3<&-
      name="${line#-- @step }"
      sql=''
    else
      sql+="$line"$'\n'
    fi

  done 3< "$HERE/$task.sql"

  run_step "$name" "$sql" "$dir"

  if [[ "$task" == 02_order_by ]]; then

    diff -u \
      "$dir/metric_de_time.tsv" \
      "$dir/metric_de_country.tsv"

    diff -u \
      "$dir/metric_all_time.tsv" \
      "$dir/metric_all_country.tsv"

    diff -u \
      "$dir/metric_de_time.tsv" \
      <(awk -F '\t' 'NR==1 || $1=="DE"' "$dir/metric_all_time.tsv")

    echo 'Все три сравнения совпали.' \
      | tee "$dir/comparison.txt"

  fi

  printf '\n=== %s: OK ===\n' "$task"
}

if [[ $# -eq 0 ]]; then
  set -- 01 02 03 04
fi

for task in "$@"; do
  case "$task" in

    01)
      run_task 01_report
      ;;

    02)
      run_task 02_order_by
      ;;

    03)
      run_task 03_codecs
      ;;

    04)
      run_task 04_mv
      ;;

    *)
      echo "Неизвестное задание: $task (допустимы 01 02 03 04)" >&2
      exit 2
      ;;

  esac
done

printf '\nГотово. Результаты: %s\n' "$OUT"