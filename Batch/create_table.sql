-- 같은 원본 파일의 같은 줄은 한 행만 저장합니다.
CREATE TABLE IF NOT EXISTS public.traffic_batch44 (
    source_file_sha256 text NOT NULL,
    source_line integer NOT NULL CHECK (source_line >= 1),
    station_id integer NOT NULL,
    sensor_id integer NOT NULL,
    source_time bigint NOT NULL,
    sensor_value double precision,
    mqtt_topic text NOT NULL,
    raw_json text NOT NULL,
    -- 처음 저장된 메시지를 Kafka에서 다시 찾을 때 쓰는 위치입니다.
    kafka_topic text NOT NULL,
    kafka_partition integer NOT NULL,
    kafka_offset bigint NOT NULL,
    PRIMARY KEY (source_file_sha256, source_line)
);
