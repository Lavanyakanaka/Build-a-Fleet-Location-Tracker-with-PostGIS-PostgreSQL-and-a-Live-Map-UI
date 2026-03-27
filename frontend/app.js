const API_BASE = window.API_BASE || '/api';

const map = L.map('map').setView([40.7128, -74.006], 12);
L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
  maxZoom: 19,
  attribution: '&copy; OpenStreetMap contributors',
}).addTo(map);

const vehicleMarkers = new Map();
const geofenceLayers = new Map();

const nearestResults = document.getElementById('nearest-results');
const alertHistory = document.getElementById('alert-history');

function addAlertLine(text) {
  const li = document.createElement('li');
  li.textContent = text;
  alertHistory.prepend(li);

  while (alertHistory.children.length > 30) {
    alertHistory.removeChild(alertHistory.lastChild);
  }
}

async function loadBootstrap() {
  const response = await fetch(`${API_BASE}/bootstrap`);
  const data = await response.json();

  data.geofences.forEach((geofence) => {
    const [ring] = geofence.geojson.coordinates;
    const latLngs = ring.map(([lon, lat]) => [lat, lon]);
    const polygon = L.polygon(latLngs, { color: '#2563eb', weight: 2 }).addTo(map);
    polygon.bindPopup(`Geofence: ${geofence.name}`);

    geofenceLayers.set(geofence.id, polygon);
    setTimeout(() => {
      const element = polygon.getElement();
      if (element) {
        element.setAttribute('data-testid', `geofence-polygon-${geofence.id}`);
      }
    }, 0);
  });

  data.depots.forEach((depot) => {
    const marker = L.circleMarker([depot.lat, depot.lon], {
      radius: 8,
      color: '#0f766e',
      fillColor: '#14b8a6',
      fillOpacity: 0.9,
      weight: 2,
    }).addTo(map);

    marker.bindPopup(`Depot: ${depot.name}`);

    marker.on('click', async () => {
      const res = await fetch(
        `${API_BASE}/vehicles/nearest?lat=${depot.lat}&lon=${depot.lon}&limit=5`
      );
      const nearest = await res.json();
      nearestResults.innerHTML = '';

      nearest.forEach((vehicle) => {
        const li = document.createElement('li');
        li.textContent = `${vehicle.license_plate} - ${vehicle.distance_meters.toFixed(1)} m`;
        nearestResults.appendChild(li);
      });
    });
  });

  data.vehicles.forEach((vehicle) => {
    const marker = L.marker([vehicle.lat, vehicle.lon]).addTo(map);
    marker.bindPopup(`${vehicle.license_plate}`);
    vehicleMarkers.set(vehicle.id, marker);

    setTimeout(() => {
      const element = marker.getElement();
      if (element) {
        element.setAttribute('data-testid', `vehicle-marker-${vehicle.id}`);
      }
    }, 0);
  });
}

function connectSse() {
  const eventSource = new EventSource(`${API_BASE}/events`);

  eventSource.addEventListener('location_update', (event) => {
    const payload = JSON.parse(event.data);
    const marker = vehicleMarkers.get(payload.vehicle_id);

    if (!marker) {
      const newMarker = L.marker([payload.lat, payload.lon]).addTo(map);
      newMarker.setPopupContent(`Vehicle ${payload.vehicle_id}`);
      vehicleMarkers.set(payload.vehicle_id, newMarker);

      setTimeout(() => {
        const element = newMarker.getElement();
        if (element) {
          element.setAttribute('data-testid', `vehicle-marker-${payload.vehicle_id}`);
        }
      }, 0);
      return;
    }

    marker.setLatLng([payload.lat, payload.lon]);
  });

  eventSource.addEventListener('geofence_entry', (event) => {
    const payload = JSON.parse(event.data);
    const layer = geofenceLayers.get(payload.geofence_id);
    if (layer && layer.getElement()) {
      const el = layer.getElement();
      el.classList.add('alert-active');
      setTimeout(() => {
        el.classList.remove('alert-active');
      }, 3000);
    }
    addAlertLine(`ENTRY: vehicle ${payload.vehicle_id} -> geofence ${payload.geofence_id}`);
  });

  eventSource.addEventListener('geofence_exit', (event) => {
    const payload = JSON.parse(event.data);
    addAlertLine(`EXIT: vehicle ${payload.vehicle_id} -> geofence ${payload.geofence_id}`);
  });

  eventSource.onerror = () => {
    addAlertLine('SSE disconnected; browser will retry automatically.');
  };
}

(async () => {
  await loadBootstrap();
  connectSse();
})();
