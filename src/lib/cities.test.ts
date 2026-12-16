import { describe, expect, it } from "vitest";
import { CITIES, cityAt, dataNote, parseCityData } from "./cities";

describe("cityAt", () => {
  it("finds the city every downtown belongs to", () => {
    for (const city of CITIES) expect(cityAt(city.center)).toBe(city);
  });

  it("knows nothing about places in between or far away", () => {
    expect(cityAt([37.5485, -121.9886])).toBeNull(); // Fremont
    expect(cityAt([40.7128, -74.006])).toBeNull(); // New York
  });
});

describe("dataNote", () => {
  const data = { key: "san-jose", source: "San Jose Police Department calls", crimes: 4321, first_day: "2026-09-16", last_day: "2026-12-13" };

  it("says how many records there are, how recent they are and who published them", () => {
    expect(dataNote(data)).toBe("4,321 records, Sep 16, 2026 to Dec 13, 2026. San Jose Police Department calls.");
  });

  it("leaves out numbers the server does not have", () => {
    expect(dataNote({ ...data, crimes: null })).toBe("San Jose Police Department calls.");
    expect(dataNote(undefined)).toBeNull();
  });

  it("ignores replies that are not a list of cities", () => {
    expect(parseCityData({ error: "x" })).toEqual([]);
    expect(parseCityData([data, null, { key: 1 }])).toEqual([data]);
  });
});
