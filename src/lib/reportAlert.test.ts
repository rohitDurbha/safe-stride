import { describe, expect, it } from "vitest";
import { MAX_REPORT_CHARS, cleanReportText, contactStatus, countsTowardRoutes, emailAlertsOn, reportToast } from "./reportAlert";

describe("contactStatus", () => {
  it("reads the status the backend sends", () => {
    expect(contactStatus({ contact_status: "notified", contact_notified: true })).toBe("notified");
    expect(contactStatus({ contact_status: "alerts_off", contact_notified: false })).toBe("alerts_off");
    expect(contactStatus({ contact_status: "no_contact" })).toBe("no_contact");
    expect(contactStatus({ contact_status: "failed" })).toBe("failed");
  });

  it("falls back to contact_notified for a server without the status", () => {
    expect(contactStatus({ contact_notified: true })).toBe("notified");
    expect(contactStatus({ contact_notified: false })).toBe("failed");
  });

  it("never claims a contact was told when the reply is odd", () => {
    expect(contactStatus(null)).toBe("failed");
    expect(contactStatus({ contact_status: "sent", contact_notified: "yes" })).toBe("failed");
  });
});

describe("reportToast", () => {
  it("only says the contact was emailed when they were", () => {
    expect(reportToast("notified").description).toMatch(/emailed/);
    for (const status of ["no_contact", "alerts_off", "limited", "failed"] as const) {
      expect(reportToast(status).description).not.toMatch(/has been emailed/);
    }
  });

  it("warns when a contact exists but was not reached", () => {
    expect(reportToast("alerts_off")).toMatchObject({ warn: true, title: "Report saved, contact not alerted" });
    expect(reportToast("alerts_off").description).toMatch(/switched off/);
    expect(reportToast("failed")).toMatchObject({ warn: true });
    expect(reportToast("no_contact").warn).toBe(false);
  });
});

describe("limited alerts", () => {
  it("reads the limited status and tells the reporter to call their contact", () => {
    expect(contactStatus({ contact_status: "limited", contact_notified: false })).toBe("limited");
    const toast = reportToast("limited");
    expect(toast).toMatchObject({ warn: true, title: "Report saved, contact not alerted" });
    expect(toast.description).toMatch(/already got several alerts/);
    expect(toast.description).toMatch(/Call them/);
  });
});

describe("emailAlertsOn", () => {
  it("reads a clear yes or no and treats anything else as unknown", () => {
    expect(emailAlertsOn({ email: true })).toBe(true);
    expect(emailAlertsOn({ email: false })).toBe(false);
    expect(emailAlertsOn({})).toBeNull();
    expect(emailAlertsOn(null)).toBeNull();
  });
});

describe("cleanReportText", () => {
  it("trims, rejects blank text and caps at the backend's limit", () => {
    expect(cleanReportText("  a man followed me  ")).toBe("a man followed me");
    expect(cleanReportText("   \n ")).toBe("");
    expect(cleanReportText("a".repeat(5000))).toHaveLength(MAX_REPORT_CHARS);
  });
});

describe("reports without a known place", () => {
  it("does not claim they count toward routes", () => {
    expect(countsTowardRoutes({ counts_toward_routes: false })).toBe(false);
    expect(countsTowardRoutes({})).toBe(true);
    expect(reportToast("no_contact", false).description).not.toContain("counts toward nearby routes");
    expect(reportToast("no_contact").description).toContain("counts toward nearby routes");
  });
});
