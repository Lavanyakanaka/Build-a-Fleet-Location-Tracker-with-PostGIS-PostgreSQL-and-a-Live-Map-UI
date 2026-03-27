import os
import random
import time
from datetime import datetime, timezone

import psycopg2
from psycopg2.extras import execute_values
from psycopg2 import InterfaceError, OperationalError

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://fleet_user:fleet_password@db:5432/fleet_tracker")
SIMULATOR_INTERVAL_SECONDS = float(os.getenv("SIMULATOR_INTERVAL_SECONDS", "2"))
SIMULATOR_MODE = os.getenv("SIMULATOR_MODE", "run")
VEHICLE_COUNT = int(os.getenv("SIMULATOR_VEHICLE_COUNT", "50"))
BENCHMARK_RECORDS = int(os.getenv("BENCHMARK_RECORDS", "10000"))

RANDOM_SEED = int(os.getenv("SIMULATOR_RANDOM_SEED", "42"))
random.seed(RANDOM_SEED)

ROUTES = [
    [(-74.015, 40.705), (-74.000, 40.720), (-73.985, 40.730), (-73.970, 40.745)],
    [(-74.010, 40.730), (-73.995, 40.740), (-73.980, 40.755), (-73.970, 40.770)],
    [(-74.020, 40.715), (-74.005, 40.725), (-73.990, 40.735), (-73.975, 40.745)],
    [(-74.005, 40.700), (-73.995, 40.715), (-73.985, 40.730), (-73.975, 40.745)],
]


def connect_with_retry(max_wait_seconds: int = 180):
    start = time.time()
    while True:
        try:
            return psycopg2.connect(DATABASE_URL)
        except Exception as exc:
            if time.time() - start > max_wait_seconds:
                raise RuntimeError("Could not connect to database within retry window") from exc
            print(f"[simulator] waiting for db: {exc}")
            time.sleep(2)


def ensure_vehicles(conn, vehicle_count: int):
    with conn.cursor() as cur:
        values = []
        for i in range(1, vehicle_count + 1):
            plate = "TEST-123" if i == 1 else f"SIM-{i:03d}"
            vehicle_type = random.choice(["Van", "Truck", "Bike"])
            values.append((i, plate, vehicle_type))

        execute_values(
            cur,
            """
            INSERT INTO vehicles (id, license_plate, type)
            VALUES %s
            ON CONFLICT (id)
            DO UPDATE SET license_plate = EXCLUDED.license_plate, type = EXCLUDED.type;
            """,
            values,
        )

        cur.execute("SELECT setval('vehicles_id_seq', GREATEST((SELECT COALESCE(MAX(id), 1) FROM vehicles), 1));")
    conn.commit()


def interpolate(route, progress):
    segment_count = len(route) - 1
    scaled = progress * segment_count
    segment_idx = int(scaled) % segment_count
    local_t = scaled - int(scaled)

    lon1, lat1 = route[segment_idx]
    lon2, lat2 = route[segment_idx + 1]

    lon = lon1 + (lon2 - lon1) * local_t
    lat = lat1 + (lat2 - lat1) * local_t
    return lon, lat


def generate_events(vehicle_count: int, tick: int):
    timestamp = datetime.now(timezone.utc)
    events = []

    for vehicle_id in range(1, vehicle_count + 1):
        route = ROUTES[(vehicle_id - 1) % len(ROUTES)]
        progress = ((tick * 0.03) + ((vehicle_id % 10) * 0.01)) % 1.0
        lon, lat = interpolate(route, progress)

        lon += random.uniform(-0.0008, 0.0008)
        lat += random.uniform(-0.0008, 0.0008)
        speed = max(10, int(random.gauss(42, 8)))

        events.append((vehicle_id, timestamp, lon, lat, speed))

    return events


def insert_single(conn, events):
    with conn.cursor() as cur:
        for vehicle_id, ts, lon, lat, speed in events:
            cur.execute(
                """
                INSERT INTO location_events (vehicle_id, timestamp, position, speed_kmh)
                VALUES (%s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326), %s);
                """,
                (vehicle_id, ts, lon, lat, speed),
            )
    conn.commit()


def insert_batch(conn, events):
    with conn.cursor() as cur:
        execute_values(
            cur,
            """
            INSERT INTO location_events (vehicle_id, timestamp, position, speed_kmh)
            VALUES %s;
            """,
            [
                (vehicle_id, ts, f"SRID=4326;POINT({lon} {lat})", speed)
                for vehicle_id, ts, lon, lat, speed in events
            ],
            template="(%s, %s, ST_GeomFromEWKT(%s), %s)",
            page_size=1000,
        )
    conn.commit()


def benchmark(conn, total_records: int):
    print(f"[benchmark] Running with {total_records} records")

    synthetic = []
    now = datetime.now(timezone.utc)
    for i in range(total_records):
        vehicle_id = (i % VEHICLE_COUNT) + 1
        route = ROUTES[i % len(ROUTES)]
        progress = (i % 1000) / 1000.0
        lon, lat = interpolate(route, progress)
        synthetic.append((vehicle_id, now, lon, lat, random.randint(25, 60)))

    with conn.cursor() as cur:
        cur.execute("TRUNCATE TABLE location_events RESTART IDENTITY;")
    conn.commit()

    start = time.perf_counter()
    insert_single(conn, synthetic)
    single_time = time.perf_counter() - start

    with conn.cursor() as cur:
        cur.execute("TRUNCATE TABLE location_events RESTART IDENTITY;")
    conn.commit()

    start = time.perf_counter()
    insert_batch(conn, synthetic)
    batch_time = time.perf_counter() - start

    speedup = single_time / batch_time if batch_time > 0 else float("inf")

    print(f"[benchmark] single_insert_seconds={single_time:.4f}")
    print(f"[benchmark] batch_insert_seconds={batch_time:.4f}")
    print(f"[benchmark] speedup_x={speedup:.2f}")


def run():
    conn = connect_with_retry()
    tick = 0

    try:
        ensure_vehicles(conn, VEHICLE_COUNT)

        if SIMULATOR_MODE == "benchmark":
            benchmark(conn, BENCHMARK_RECORDS)
            return

        while True:
            try:
                if conn.closed != 0:
                    conn = connect_with_retry()
                    ensure_vehicles(conn, VEHICLE_COUNT)

                events = generate_events(VEHICLE_COUNT, tick)
                insert_batch(conn, events)
                tick += 1
                time.sleep(SIMULATOR_INTERVAL_SECONDS)
            except (OperationalError, InterfaceError) as exc:
                print(f"[simulator] db connection lost; reconnecting: {exc}")
                try:
                    conn.close()
                except Exception:
                    pass
                time.sleep(2)
                conn = connect_with_retry()
                ensure_vehicles(conn, VEHICLE_COUNT)
    finally:
        try:
            conn.close()
        except Exception:
            pass


if __name__ == "__main__":
    run()
