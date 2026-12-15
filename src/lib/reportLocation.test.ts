import { describe, expect, it } from "vitest";
import { devicePosition, reportLocation } from "./reportLocation";
import type { LatLon } from "./mapSetup";

const PIN: LatLon = [37.8044, -122.2711];
const HERE: LatLon = [37.7749, -122.2194];

const geolocation = (answer: "here" | "denied" | "never") => ({
  getCurrentPosition: (ok: PositionCallback, fail?: PositionErrorCallback | null) => {
    if (answer === "here") ok({ coords: { latitude: HERE[0], longitude: HERE[1] } } as GeolocationPosition);
    if (answer === "denied") fail?.({ code: 1 } as GeolocationPositionError);
  },
});

describe("reportLocation", () => {
  it("uses the position the device gave", async () => {
    expect(await reportLocation(devicePosition(geolocation("here")), PIN)).toEqual({ coords: HERE, source: "device" });
  });

  it("waits for a position that is still on its way instead of sending the pin", async () => {
    const late = new Promise<LatLon>((resolve) => setTimeout(() => resolve(HERE), 20));
    expect(await reportLocation(late, PIN, 1000)).toEqual({ coords: HERE, source: "device" });
  });

  it("says the place is only the map pin when the device refuses or cannot tell", async () => {
    expect(await reportLocation(devicePosition(geolocation("denied")), PIN)).toEqual({ coords: PIN, source: "map" });
    expect(await reportLocation(devicePosition(undefined), PIN)).toEqual({ coords: PIN, source: "map" });
  });

  it("does not hold a report back when the permission prompt is never answered", async () => {
    expect(await reportLocation(devicePosition(geolocation("never")), PIN, 10)).toEqual({ coords: PIN, source: "map" });
  });
});
