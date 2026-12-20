package ru.cu;

import org.apache.kafka.common.TopicPartition;
import org.apache.kafka.common.serialization.Serdes;
import org.apache.kafka.common.utils.Bytes;
import org.apache.kafka.streams.KafkaStreams;
import org.apache.kafka.streams.KeyValue;
import org.apache.kafka.streams.StreamsBuilder;
import org.apache.kafka.streams.StreamsConfig;
import org.apache.kafka.streams.Topology;
import org.apache.kafka.streams.kstream.Consumed;
import org.apache.kafka.streams.kstream.Grouped;
import org.apache.kafka.streams.kstream.KStream;
import org.apache.kafka.streams.kstream.Materialized;
import org.apache.kafka.streams.kstream.Named;
import org.apache.kafka.streams.kstream.Produced;
import org.apache.kafka.streams.kstream.Repartitioned;
import org.apache.kafka.streams.processor.StateRestoreListener;
import org.apache.kafka.streams.processor.api.FixedKeyProcessor;
import org.apache.kafka.streams.processor.api.FixedKeyProcessorContext;
import org.apache.kafka.streams.processor.api.FixedKeyRecord;
import org.apache.kafka.streams.state.Stores;
import org.apache.kafka.streams.state.KeyValueStore;
import org.apache.kafka.streams.state.WindowStore;
import org.apache.kafka.streams.state.WindowStoreIterator;

import java.time.Duration;
import java.util.List;
import java.util.Properties;
import java.util.concurrent.CountDownLatch;

/**
 * Сервис переводов между счетами на Kafka Streams – заготовка домашней работы по неделям 13–14.
 * <p/>
 * Параметры передаются переменными окружения (их задаёт сервис streams в compose.yaml):
 *   BOOTSTRAP      адреса брокеров
 *   INPUT_TOPIC    входной топик, по умолчанию transfers
 *   OUTPUT_PREFIX  префикс выходных топиков: <префикс>.ledger, <префикс>.balances, <префикс>.duplicates
 *   GUARANTEE      at_least_once или exactly_once
 * <p/>
 * Сборка: mvn package, результат – target/transfers-streams.jar.
 */
public class TransferStreamsApp {

    private static final String SEEN_STORE = "seen-transfers";
    private static final Duration DEDUP_WINDOW = Duration.ofMinutes(1);
    private static final Duration SEEN_RETENTION = Duration.ofMinutes(2);

    record Config(String bootstrap, String inputTopic, String outputPrefix, String guarantee) {

        static Config fromEnv() {
            return new Config(
                env("BOOTSTRAP", "kafka-1:9092,kafka-2:9092,kafka-3:9092"),
                env("INPUT_TOPIC", "transfers"),
                env("OUTPUT_PREFIX", null),
                env("GUARANTEE", "exactly_once")
            );
        }

        String ledgerTopic() { return outputPrefix + ".ledger"; }
        String balancesTopic() { return outputPrefix + ".balances"; }
        String duplicatesTopic() { return outputPrefix + ".duplicates"; }

        private static String env(String name, String defaultValue) {
            String value = System.getenv(name);
            if (value == null || value.isBlank()) {
                if (defaultValue == null) {
                    throw new IllegalArgumentException("Не задана переменная окружения " + name);
                }
                return defaultValue;
            }
            return value;
        }
    }

    public static void main(String[] args) throws InterruptedException {
        Config config = Config.fromEnv();
        System.out.println("Запуск: " + config);

        Topology topology = buildTopology(config);
        System.out.println(topology.describe());
        if (List.of(args).contains("--describe")) {
            return;
        }
        KafkaStreams streams = new KafkaStreams(topology, streamsProperties(config));
        streams.setStateListener((newState, oldState) ->
                System.out.println("Состояние приложения: " + oldState + " -> " + newState));
        streams.setGlobalStateRestoreListener(new StateRestoreListener() {
            @Override
            public void onRestoreStart(TopicPartition partition, String store, long startOffset, long endOffset) {
                System.out.printf("Восстановление %s из %s: оффсеты %d..%d%n", store, partition, startOffset, endOffset);
            }

            @Override
            public void onBatchRestored(TopicPartition partition, String store, long batchEndOffset, long numRestored) {
            }

            @Override
            public void onRestoreEnd(TopicPartition partition, String store, long totalRestored) {
                System.out.printf("Восстановление %s из %s завершено: %d записей%n", store, partition, totalRestored);
            }
        });

        CountDownLatch stopped = new CountDownLatch(1);
        Runtime.getRuntime().addShutdownHook(new Thread(() -> {
            streams.close(Duration.ofSeconds(30));
            stopped.countDown();
        }));
        streams.start();
        stopped.await();
    }

    static Properties streamsProperties(Config config) {
        Properties props = new Properties();
        props.put(StreamsConfig.APPLICATION_ID_CONFIG, "transfers-" + config.outputPrefix());
        props.put(StreamsConfig.BOOTSTRAP_SERVERS_CONFIG, config.bootstrap());
        props.put(StreamsConfig.PROCESSING_GUARANTEE_CONFIG, switch (config.guarantee()) {
            case "exactly_once" -> StreamsConfig.EXACTLY_ONCE_V2;
            case "at_least_once" -> StreamsConfig.AT_LEAST_ONCE;
            default -> throw new IllegalArgumentException("Неизвестная гарантия: " + config.guarantee());
        });
        props.put(StreamsConfig.DEFAULT_KEY_SERDE_CLASS_CONFIG, Serdes.String().getClass());
        props.put(StreamsConfig.DEFAULT_VALUE_SERDE_CLASS_CONFIG, Serdes.String().getClass());
        props.put(StreamsConfig.REPLICATION_FACTOR_CONFIG, 3);
        props.put(StreamsConfig.topicPrefix("min.insync.replicas"), 2);
        props.put(StreamsConfig.COMMIT_INTERVAL_MS_CONFIG,
                config.guarantee().equals("exactly_once") ? 1000 : 10000);
        props.put("statestore.cache.max.bytes", 0);
        props.put(StreamsConfig.consumerPrefix("auto.offset.reset"), "earliest");
        props.put(StreamsConfig.consumerPrefix("session.timeout.ms"), 10000);
        props.put(StreamsConfig.consumerPrefix("heartbeat.interval.ms"), 2000);
        props.put(StreamsConfig.consumerPrefix("group.protocol"), "classic");
        props.put(StreamsConfig.producerPrefix("acks"), "all");
        return props;
    }

    static Topology buildTopology(Config config) {
        StreamsBuilder builder = new StreamsBuilder();
        builder.addStateStore(Stores.windowStoreBuilder(
                Stores.persistentWindowStore(SEEN_STORE, SEEN_RETENTION, DEDUP_WINDOW, false),
                Serdes.String(), Serdes.Long()));

        KStream<String, DedupResult> classified = builder
                .stream(config.inputTopic(), Consumed.with(Serdes.String(), Serdes.String()))
                .processValues(Deduplicate::new, Named.as("deduplicate"), SEEN_STORE);

        classified.filter((id, result) -> result.duplicate(), Named.as("duplicates-only"))
                .mapValues(DedupResult::value)
                .to(config.duplicatesTopic(), Produced.with(Serdes.String(), Serdes.String()));

        KStream<String, String> postings = classified
                .filter((id, result) -> !result.duplicate(), Named.as("new-transfers"))
                .flatMap((id, result) -> {
                    String[] fields = result.value().split(" ");
                    long amount = Long.parseLong(fields[2]);
                    return List.of(KeyValue.pair(fields[0], id + " -" + amount),
                            KeyValue.pair(fields[1], id + " +" + amount));
                }, Named.as("create-postings"))
                .repartition(Repartitioned.<String, String>as("postings-by-account")
                        .withKeySerde(Serdes.String()).withValueSerde(Serdes.String())
                        .withNumberOfPartitions(6));

        postings.to(config.ledgerTopic(), Produced.with(Serdes.String(), Serdes.String()));
        postings.groupByKey(Grouped.with(Serdes.String(), Serdes.String()))
                .aggregate(() -> 0L,
                        (account, posting, balance) -> balance + Long.parseLong(posting.split(" ")[1]),
                        Materialized.<String, Long, KeyValueStore<Bytes, byte[]>>as("account-balances")
                                .withKeySerde(Serdes.String()).withValueSerde(Serdes.Long())
                                .withCachingDisabled())
                .toStream()
                .mapValues(String::valueOf)
                .to(config.balancesTopic(), Produced.with(Serdes.String(), Serdes.String()));
        return builder.build();
    }

    private record DedupResult(String value, boolean duplicate) {}

    private static final class Deduplicate implements FixedKeyProcessor<String, String, DedupResult> {
        private FixedKeyProcessorContext<String, DedupResult> context;
        private WindowStore<String, Long> seen;

        @Override
        public void init(FixedKeyProcessorContext<String, DedupResult> context) {
            this.context = context;
            seen = context.getStateStore(SEEN_STORE);
        }

        @Override
        public void process(FixedKeyRecord<String, String> record) {
            long timestamp = record.timestamp();
            long from = Math.max(0, timestamp - DEDUP_WINDOW.toMillis());
            long to = timestamp + DEDUP_WINDOW.toMillis();
            boolean duplicate;
            try (WindowStoreIterator<Long> matches = seen.fetch(record.key(), from, to)) {
                duplicate = matches.hasNext();
            }
            if (!duplicate) {
                seen.put(record.key(), timestamp, timestamp);
            }
            context.forward(record.withValue(new DedupResult(record.value(), duplicate)));
        }
    }
}
