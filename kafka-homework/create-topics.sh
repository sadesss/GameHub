#!/bin/sh
# Usage: docker compose run --rm tools create-topics.sh <prefix>
set -eu

PREFIX=${1:-}
case "$PREFIX" in
    ''|*[!a-zA-Z0-9._-]*) echo 'Укажите допустимый префикс топиков' >&2; exit 2 ;;
esac
BS=${BS:-kafka-1:9092,kafka-2:9092,kafka-3:9092}
TOPIC=${TOPIC:-transfers}

topics() {
    kafka-topics.sh --bootstrap-server "$BS" "$@"
}

# У контроллера и брокеров может занять несколько секунд регистрация.
attempt=0
until topics --list >/dev/null; do
    attempt=$((attempt + 1))
    [ "$attempt" -lt 20 ] || exit 1
    sleep 2
done

for topic in "$TOPIC" "$PREFIX.ledger" "$PREFIX.balances" "$PREFIX.duplicates"; do
    topics --delete --if-exists --topic "$topic"
done

for topic in "$TOPIC" "$PREFIX.ledger" "$PREFIX.balances" "$PREFIX.duplicates"; do
    attempt=0
    while topics --list | grep -Fxq "$topic"; do
        attempt=$((attempt + 1))
        [ "$attempt" -lt 30 ] || exit 1
        sleep 2
    done
    case "$topic" in
        "$PREFIX.balances") policy=compact ;;
        *) policy=delete ;;
    esac
    attempt=0
    until topics --create --if-not-exists --topic "$topic" \
        --partitions 6 --replication-factor 3 \
        --config min.insync.replicas=2 --config cleanup.policy="$policy" \
        --config retention.ms=-1 --config retention.bytes=-1; do
        attempt=$((attempt + 1))
        [ "$attempt" -lt 20 ] || exit 1
        sleep 2
    done
    topics --describe --topic "$topic"
done
