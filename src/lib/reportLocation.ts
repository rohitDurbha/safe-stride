import type { LatLon } from "./mapSetup";

/**
 * Where a report says it happened.
 *
 * "device" is the position the phone or computer gave. "map" is only the pin
 * the map was showing, which starts in downtown Oakland and may be nowhere
 * near the reporter, so it must never be passed on as their position.
 */
export interface ReportLocation {
  coords: LatLon;
  source: "device" | "map";
}

/** How long a report being sent waits for a position that is still coming. */
export const POSITION_WAIT_MS = 5000;

type Geolocator = Pick<Geolocation, "getCurrentPosition">;

/** Ask the device for its position. Resolves to null when it will not say. */
export function devicePosition(geolocation: Geolocator | undefined): Promise<LatLon | null> {
  return new Promise((resolve) => {
    if (!geolocation) {
      resolve(null);
      return;
    }
    geolocation.getCurrentPosition(
      (pos) => resolve([pos.coords.latitude, pos.coords.longitude]),
      () => resolve(null),
      { enableHighAccuracy: true, timeout: 10000 },
    );
  });
}

/**
 * The place to send with a report. Waits a moment for a position that is on
 * its way, then settles for the map pin and says so. A permission prompt
 * nobody answers never settles on its own, so the wait has a limit.
 */
export async function reportLocation(
  position: Promise<LatLon | null>,
  mapPin: LatLon,
  waitMs: number = POSITION_WAIT_MS,
): Promise<ReportLocation> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const limit = new Promise<null>((resolve) => {
    timer = setTimeout(() => resolve(null), waitMs);
  });
  const coords = await Promise.race([position, limit]);
  clearTimeout(timer);
  return coords ? { coords, source: "device" } : { coords: mapPin, source: "map" };
}
