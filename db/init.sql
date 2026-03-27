CREATE EXTENSION IF NOT EXISTS postgis;

CREATE TABLE IF NOT EXISTS vehicles (
    id SERIAL PRIMARY KEY,
    license_plate VARCHAR(255) UNIQUE NOT NULL,
    type VARCHAR(255)
);

CREATE TABLE IF NOT EXISTS depots (
    id SERIAL PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    location GEOMETRY(Point, 4326) NOT NULL
);

CREATE TABLE IF NOT EXISTS geofences (
    id SERIAL PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    area GEOMETRY(Polygon, 4326) NOT NULL
);

CREATE TABLE IF NOT EXISTS location_events (
    id BIGSERIAL PRIMARY KEY,
    vehicle_id INTEGER REFERENCES vehicles(id) ON DELETE CASCADE,
    timestamp TIMESTAMPTZ NOT NULL,
    position GEOMETRY(Point, 4326) NOT NULL,
    speed_kmh INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS vehicle_geofence_state (
    vehicle_id INTEGER NOT NULL REFERENCES vehicles(id) ON DELETE CASCADE,
    geofence_id INTEGER NOT NULL REFERENCES geofences(id) ON DELETE CASCADE,
    inside BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (vehicle_id, geofence_id)
);

CREATE INDEX IF NOT EXISTS idx_depots_location ON depots USING GIST (location);
CREATE INDEX IF NOT EXISTS idx_geofences_area ON geofences USING GIST (area);
CREATE INDEX IF NOT EXISTS idx_location_events_position ON location_events USING GIST (position);
CREATE INDEX IF NOT EXISTS idx_location_events_vehicle_timestamp ON location_events (vehicle_id, timestamp DESC);

INSERT INTO vehicles (id, license_plate, type)
VALUES (1, 'TEST-123', 'Van')
ON CONFLICT (id) DO UPDATE SET license_plate = EXCLUDED.license_plate, type = EXCLUDED.type;

INSERT INTO depots (id, name, location)
VALUES (
    1,
    'Test Depot',
    ST_SetSRID(ST_MakePoint(-74.0060, 40.7128), 4326)
)
ON CONFLICT (id) DO UPDATE SET
    name = EXCLUDED.name,
    location = EXCLUDED.location;

INSERT INTO geofences (id, name, area)
VALUES (
    1,
    'Test Geofence',
    ST_SetSRID(
        ST_GeomFromText('POLYGON((-74.01 40.71, -74.00 40.71, -74.00 40.72, -74.01 40.72, -74.01 40.71))'),
        4326
    )
)
ON CONFLICT (id) DO UPDATE SET
    name = EXCLUDED.name,
    area = EXCLUDED.area;

INSERT INTO geofences (id, name, area)
VALUES (
    2,
    'Midtown Geofence',
    ST_SetSRID(
        ST_GeomFromText('POLYGON((-73.995 40.748, -73.975 40.748, -73.975 40.765, -73.995 40.765, -73.995 40.748))'),
        4326
    )
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO depots (id, name, location)
VALUES (
    2,
    'Midtown Depot',
    ST_SetSRID(ST_MakePoint(-73.9851, 40.7589), 4326)
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO location_events (vehicle_id, timestamp, position, speed_kmh)
VALUES (
    1,
    NOW(),
    ST_SetSRID(ST_MakePoint(-74.0060, 40.7128), 4326),
    30
);

SELECT setval('vehicles_id_seq', GREATEST((SELECT COALESCE(MAX(id), 1) FROM vehicles), 1));
SELECT setval('depots_id_seq', GREATEST((SELECT COALESCE(MAX(id), 1) FROM depots), 1));
SELECT setval('geofences_id_seq', GREATEST((SELECT COALESCE(MAX(id), 1) FROM geofences), 1));
