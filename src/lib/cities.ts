import type { LatLon } from "./mapSetup";

export type CityKey = "oakland" | "san-francisco" | "san-jose";

/** A city SafeStride covers. The boxes match backend/cities.py. */
export interface City {
  key: CityKey;
  name: string;
  /** Downtown, where the map starts. */
  center: LatLon;
  south: number;
  north: number;
  west: number;
  east: number;
}

export const CITIES: readonly City[] = [
  { key: "oakland", name: "Oakland", center: [37.8044, -122.2711], south: 37.7, north: 37.9, west: -122.35, east: -122.15 },
  { key: "san-francisco", name: "San Francisco", center: [37.7793, -122.4193], south: 37.7, north: 37.84, west: -122.52, east: -122.35 },
  { key: "san-jose", name: "San Jose", center: [37.3362, -121.8906], south: 37.12, north: 37.47, west: -122.05, east: -121.71 },
];

export const CITY_NAMES = "Oakland, San Francisco and San Jose";

/** The city a place belongs to, or null when SafeStride does not cover it. */
export function cityAt([lat, lon]: LatLon): City | null {
  return CITIES.find((c) => lat >= c.south && lat <= c.north && lon >= c.west && lon < c.east) ?? null;
}

/** What /cities says about one city's crime data. */
export interface CityData {
  key: string;
  source: string;
  crimes: number | null;
  first_day: string | null;
  last_day: string | null;
}

export function parseCityData(reply: unknown): CityData[] {
  if (!Array.isArray(reply)) return [];
  return reply.filter((c): c is CityData => typeof c?.key === "string" && typeof c?.source === "string");
}

function day(iso: string): string {
  // Noon keeps the date the same in every time zone.
  return new Date(`${iso}T12:00:00`).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
}

/** One line on where a city's hotspots come from and how recent they are. */
export function dataNote(data: CityData | undefined): string | null {
  if (!data) return null;
  if (!data.crimes || !data.first_day || !data.last_day) return `${data.source}.`;
  return `${data.crimes.toLocaleString("en-US")} records, ${day(data.first_day)} to ${day(data.last_day)}. ${data.source}.`;
}
