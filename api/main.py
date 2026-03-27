import asyncio
import contextlib
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://fleet_user:fleet_password@db:5432/fleet_tracker")
ALERT_POLL_SECONDS = int(os.getenv("ALERT_POLL_SECONDS", "5"))

pool = AsyncConnectionPool(conninfo=DATABASE_URL, kwargs={"row_factory": dict_row}, open=False)


class EventBroker:
    def __init__(self) -> None:
        self.clients: set[asyncio.Queue[str]] = set()
        self.lock = asyncio.Lock()

    async def subscribe(self) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=500)
        async with self.lock:
            self.clients.add(queue)
        return queue

    async def unsubscribe(self, queue: asyncio.Queue[str]) -> None:
        async with self.lock:
            if queue in self.clients:
                self.clients.remove(queue)

    async def publish(self, event_name: str, payload: dict[str, Any]) -> None:
        message = f"event: {event_name}\ndata: {json.dumps(payload)}\n\n"
        async with self.lock:
            clients = list(self.clients)
        for queue in clients:
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            await queue.put(message)


broker = EventBroker()


@asynccontextmanager
async def lifespan(_: FastAPI):
    await pool.open(wait=True)
    alert_task = asyncio.create_task(alert_engine())
    try:
        yield
    finally:
        alert_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await alert_task
        await pool.close()


app = FastAPI(title="Fleet Tracker API", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


async def fetch_all(query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(query, params)
            return await cur.fetchall()


@app.get("/api/health")
async def health() -> dict[str, str]:
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT 1")
            await cur.fetchone()
    return {"status": "ok"}


@app.get("/api/bootstrap")
async def bootstrap() -> JSONResponse:
    geofences = await fetch_all(
        """
        SELECT
            id,
            name,
            ST_AsGeoJSON(area) AS geojson
        FROM geofences
        ORDER BY id;
        """
    )
    depots = await fetch_all(
        """
        SELECT
            id,
            name,
            ST_Y(location) AS lat,
            ST_X(location) AS lon
        FROM depots
        ORDER BY id;
        """
    )
    vehicles = await fetch_all(
        """
        WITH latest AS (
            SELECT DISTINCT ON (vehicle_id)
                vehicle_id,
                timestamp,
                position,
                speed_kmh
            FROM location_events
            ORDER BY vehicle_id, timestamp DESC, id DESC
        )
        SELECT
            v.id,
            v.license_plate,
            l.timestamp,
            ST_Y(l.position) AS lat,
            ST_X(l.position) AS lon,
            l.speed_kmh
        FROM latest l
        JOIN vehicles v ON v.id = l.vehicle_id
        ORDER BY v.id;
        """
    )

    return JSONResponse(
        {
            "geofences": [
                {"id": row["id"], "name": row["name"], "geojson": json.loads(row["geojson"])}
                for row in geofences
            ],
            "depots": [
                {
                    "id": row["id"],
                    "name": row["name"],
                    "lat": row["lat"],
                    "lon": row["lon"],
                }
                for row in depots
            ],
            "vehicles": [
                {
                    "id": row["id"],
                    "license_plate": row["license_plate"],
                    "timestamp": row["timestamp"].isoformat() if row["timestamp"] else None,
                    "lat": row["lat"],
                    "lon": row["lon"],
                    "speed_kmh": row["speed_kmh"],
                }
                for row in vehicles
            ],
        }
    )


@app.get("/api/vehicles/proximity")
async def vehicles_proximity(
    lat: float = Query(...),
    lon: float = Query(...),
    radius_meters: int = Query(..., ge=1),
) -> JSONResponse:
    rows = await fetch_all(
        """
        WITH latest AS (
            SELECT DISTINCT ON (vehicle_id)
                vehicle_id,
                position,
                timestamp
            FROM location_events
            ORDER BY vehicle_id, timestamp DESC, id DESC
        )
        SELECT
            v.id,
            v.license_plate,
            ST_Y(l.position) AS lat,
            ST_X(l.position) AS lon,
            ST_Distance(
                l.position::geography,
                ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography
            ) AS distance_meters
        FROM latest l
        JOIN vehicles v ON v.id = l.vehicle_id
        WHERE ST_DWithin(
            l.position::geography,
            ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography,
            %s
        )
        ORDER BY distance_meters ASC;
        """,
        (lon, lat, lon, lat, radius_meters),
    )
    return JSONResponse(rows)


@app.get("/api/vehicles/nearest")
async def vehicles_nearest(
    lat: float = Query(...),
    lon: float = Query(...),
    limit: int = Query(5, ge=1, le=100),
) -> JSONResponse:
    rows = await fetch_all(
        """
        WITH latest AS (
            SELECT DISTINCT ON (vehicle_id)
                vehicle_id,
                position,
                timestamp
            FROM location_events
            ORDER BY vehicle_id, timestamp DESC, id DESC
        ),
        knn_candidates AS (
            SELECT
                v.id,
                v.license_plate,
                ST_Y(l.position) AS lat,
                ST_X(l.position) AS lon,
                ST_Distance(
                    l.position::geography,
                    ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography
                ) AS distance_meters
            FROM latest l
            JOIN vehicles v ON v.id = l.vehicle_id
            ORDER BY l.position <-> ST_SetSRID(ST_MakePoint(%s, %s), 4326)
            LIMIT 500
        )
        SELECT
            id,
            license_plate,
            lat,
            lon,
            distance_meters
        FROM knn_candidates
        ORDER BY distance_meters ASC
        LIMIT %s;
        """,
        (lon, lat, lon, lat, limit),
    )
    return JSONResponse(rows)


@app.get("/api/geofences/{geofence_id}/events")
async def geofence_events(geofence_id: int, minutes: int = Query(10, ge=1, le=1440)) -> JSONResponse:
    geofence = await fetch_all("SELECT id FROM geofences WHERE id = %s", (geofence_id,))
    if not geofence:
        raise HTTPException(status_code=404, detail="Geofence not found")

    rows = await fetch_all(
        """
        WITH ordered AS (
            SELECT
                le.vehicle_id,
                le.timestamp,
                le.position,
                LAG(le.position) OVER (PARTITION BY le.vehicle_id ORDER BY le.timestamp, le.id) AS prev_position
            FROM location_events le
            WHERE le.timestamp >= NOW() - make_interval(mins => %s)
        ),
        transitions AS (
            SELECT
                o.vehicle_id,
                o.timestamp,
                CASE
                    WHEN ST_Contains(g.area, o.position)
                         AND (o.prev_position IS NULL OR NOT ST_Contains(g.area, o.prev_position))
                    THEN 'entry'
                    WHEN NOT ST_Contains(g.area, o.position)
                         AND o.prev_position IS NOT NULL
                         AND ST_Contains(g.area, o.prev_position)
                    THEN 'exit'
                    ELSE NULL
                END AS event_type
            FROM ordered o
            JOIN geofences g ON g.id = %s
        )
        SELECT vehicle_id, timestamp, event_type
        FROM transitions
        WHERE event_type IS NOT NULL
        ORDER BY timestamp DESC;
        """,
        (minutes, geofence_id),
    )

    entries = [
        {"vehicle_id": row["vehicle_id"], "timestamp": row["timestamp"].isoformat(), "event_type": "entry"}
        for row in rows
        if row["event_type"] == "entry"
    ]
    exits = [
        {"vehicle_id": row["vehicle_id"], "timestamp": row["timestamp"].isoformat(), "event_type": "exit"}
        for row in rows
        if row["event_type"] == "exit"
    ]
    return JSONResponse({"entries": entries, "exits": exits})


@app.get("/api/events")
async def stream_events() -> StreamingResponse:
    queue = await broker.subscribe()

    async def event_generator():
        heartbeat_seconds = 20
        try:
            while True:
                try:
                    message = await asyncio.wait_for(queue.get(), timeout=heartbeat_seconds)
                    yield message
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
        finally:
            await broker.unsubscribe(queue)

    return StreamingResponse(event_generator(), media_type="text/event-stream")


async def alert_engine() -> None:
    last_location_event_id = 0

    while True:
        try:
            async with pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("SELECT COALESCE(MAX(id), 0) AS max_id FROM location_events;")
                    max_row = await cur.fetchone()
                    max_id = int(max_row["max_id"]) if max_row else 0

                    if max_id > last_location_event_id:
                        await cur.execute(
                            """
                            SELECT id, vehicle_id, timestamp, ST_Y(position) AS lat, ST_X(position) AS lon
                            FROM location_events
                            WHERE id > %s
                            ORDER BY id ASC;
                            """,
                            (last_location_event_id,),
                        )
                        updates = await cur.fetchall()
                        for update in updates:
                            await broker.publish(
                                "location_update",
                                {
                                    "event_id": update["id"],
                                    "vehicle_id": update["vehicle_id"],
                                    "timestamp": update["timestamp"].isoformat(),
                                    "lat": update["lat"],
                                    "lon": update["lon"],
                                },
                            )
                        last_location_event_id = max_id

                    await cur.execute(
                        """
                        WITH latest AS (
                            SELECT DISTINCT ON (le.vehicle_id)
                                le.vehicle_id,
                                le.position,
                                le.timestamp
                            FROM location_events le
                            ORDER BY le.vehicle_id, le.timestamp DESC, le.id DESC
                        )
                        SELECT l.vehicle_id, g.id AS geofence_id
                        FROM latest l
                        JOIN geofences g ON ST_Contains(g.area, l.position);
                        """
                    )
                    current_rows = await cur.fetchall()
                    current_set = {(row["vehicle_id"], row["geofence_id"]) for row in current_rows}

                    await cur.execute("SELECT vehicle_id, geofence_id FROM vehicle_geofence_state WHERE inside = TRUE;")
                    existing_rows = await cur.fetchall()
                    existing_set = {(row["vehicle_id"], row["geofence_id"]) for row in existing_rows}

                    entries = current_set - existing_set
                    exits = existing_set - current_set

                    now = datetime.now(timezone.utc).isoformat()

                    for vehicle_id, geofence_id in entries:
                        await cur.execute(
                            """
                            INSERT INTO vehicle_geofence_state (vehicle_id, geofence_id, inside, updated_at)
                            VALUES (%s, %s, TRUE, NOW())
                            ON CONFLICT (vehicle_id, geofence_id)
                            DO UPDATE SET inside = EXCLUDED.inside, updated_at = NOW();
                            """,
                            (vehicle_id, geofence_id),
                        )
                        await broker.publish(
                            "geofence_entry",
                            {
                                "vehicle_id": vehicle_id,
                                "geofence_id": geofence_id,
                                "timestamp": now,
                            },
                        )

                    for vehicle_id, geofence_id in exits:
                        await cur.execute(
                            "DELETE FROM vehicle_geofence_state WHERE vehicle_id = %s AND geofence_id = %s;",
                            (vehicle_id, geofence_id),
                        )
                        await broker.publish(
                            "geofence_exit",
                            {
                                "vehicle_id": vehicle_id,
                                "geofence_id": geofence_id,
                                "timestamp": now,
                            },
                        )

                await conn.commit()
        except Exception as exc:
            print(f"[alert-engine] error: {exc}")

        await asyncio.sleep(ALERT_POLL_SECONDS)
