# Fleet Location Tracker (PostGIS + PostgreSQL + FastAPI + SSE + Leaflet)

Production-style real-time fleet tracking system with:

- PostgreSQL + PostGIS spatial schema and GIST indexes
- FastAPI backend for geospatial queries and SSE event stream
- Python simulator generating live telemetry for 50 vehicles
- Leaflet-based live map UI with real-time updates and geofence alerts
- Fully containerized startup with Docker Compose

## Quick Start

1. Copy environment file:

```bash
cp .env.example .env
```

2. Start all services:

```bash
docker-compose up --build -d
```

3. Open:

- Frontend: http://localhost:18081
- API docs: http://localhost:8000/docs

Host-exposed ports used by this compose setup:

- PostgreSQL: `localhost:5433` (container port `5432`)
- API: `localhost:8000`
- Frontend: `localhost:18081`

## Services

- `db`: PostGIS-enabled PostgreSQL (`postgis/postgis` image)
- `api`: FastAPI server with geospatial endpoints + SSE
- `simulator`: telemetry producer for 50 vehicles (2s update cadence)
- `frontend`: Nginx-served Leaflet application

## Schema

Initialized automatically from `db/init.sql` via `/docker-entrypoint-initdb.d/`.

Required tables:

- `vehicles`
- `depots`
- `geofences`
- `location_events`

Extra table:

- `vehicle_geofence_state` (tracks latest inside/outside membership for alert deduping)

Required GIST indexes:

- `idx_depots_location` on `depots(location)`
- `idx_geofences_area` on `geofences(area)`
- `idx_location_events_position` on `location_events(position)`

## API Endpoints

### 1) Vehicles in Radius

`GET /api/vehicles/proximity?lat=40.71&lon=-74.00&radius_meters=500`

Uses `ST_DWithin(...::geography, ...::geography, radius_meters)` on latest-known vehicle positions.

### 2) N Nearest Vehicles

`GET /api/vehicles/nearest?lat=40.7&lon=-74.0&limit=5`

Uses KNN ordering via `<->` with a geometry point and returns `distance_meters` using `ST_Distance(...::geography, ...::geography)`.

### 3) Geofence Entry/Exit Events in Last N Minutes

`GET /api/geofences/{geofence_id}/events?minutes=10`

Uses `LAG()` and `ST_Contains` to detect boundary crossings.

### 4) SSE Stream

`GET /api/events`

Emits:

- `location_update`
- `geofence_entry`
- `geofence_exit`

Heartbeat comments are sent periodically to keep the stream alive.

## Frontend Contract Notes

- Map container has `data-testid="map-container"`.
- Geofence layer path elements are tagged as `data-testid="geofence-polygon-{id}"`.
- Vehicle marker icon elements are tagged as `data-testid="vehicle-marker-{id}"`.
- Geofence entry adds CSS class `alert-active` for 3 seconds.

## Simulator + Ingestion Benchmark

The simulator supports two modes:

- `SIMULATOR_MODE=run` (default): continuous live updates
- `SIMULATOR_MODE=benchmark`: inserts 10,000 records and prints timing for:
  - Method A: single inserts
  - Method B: batch insert (`execute_values`)

Run benchmark:

```bash
docker-compose run --rm -e SIMULATOR_MODE=benchmark simulator
```

Example output fields printed:

- `single_insert_seconds`
- `batch_insert_seconds`
- `speedup_x`

Measured benchmark findings (10,000 rows):

- Method A (single inserts): `10.7764s`
- Method B (batch inserts): `0.6057s`
- Batch speedup: `17.79x`

## Validation Queries

### Distinct vehicles receiving data

```sql
SELECT COUNT(DISTINCT vehicle_id) FROM location_events;
```

### Event growth over time

```sql
SELECT COUNT(*) FROM location_events;
```

### Verify required indexes

```sql
SELECT indexname, indexdef
FROM pg_indexes
WHERE tablename IN ('depots', 'geofences', 'location_events');
```

## Seeded Test Data

`submission.json` is mirrored by startup seed data:

- Depot `id=1`, `name=Test Depot`, at (40.7128, -74.0060)
- Geofence `id=1`, `name=Test Geofence`, polygon coordinates as specified
- Vehicle `id=1`, `license_plate=TEST-123`

## Stop

```bash
docker-compose down
```
