/**
 * What an incident report did about the reporter's emergency contact.
 *
 * The backend answers with one of these statuses, and this file turns it into
 * the words the app shows. A safety app must never let someone believe their
 * contact was told when no email went out.
 */
export type ContactStatus = "notified" | "no_contact" | "alerts_off" | "limited" | "failed";

const STATUSES: ContactStatus[] = ["notified", "no_contact", "alerts_off", "limited", "failed"];

/** Read the status from a report reply, including replies from older servers. */
export function contactStatus(reply: unknown): ContactStatus {
  const data = (reply && typeof reply === "object" ? reply : {}) as {
    contact_status?: unknown;
    contact_notified?: unknown;
  };
  if (STATUSES.includes(data.contact_status as ContactStatus)) return data.contact_status as ContactStatus;
  return data.contact_notified === true ? "notified" : "failed";
}

export interface ReportToast {
  title: string;
  description: string;
  /** True when the reporter should know their contact was not reached. */
  warn: boolean;
}

/** Whether the server put the report on the map. Older servers always did. */
export function countsTowardRoutes(reply: unknown): boolean {
  return ((reply && typeof reply === "object" ? reply : {}) as { counts_toward_routes?: unknown }).counts_toward_routes !== false;
}

export function reportToast(status: ContactStatus, counts = true): ReportToast {
  switch (status) {
    case "notified":
      return { title: "Report sent", description: "Your emergency contact has been emailed.", warn: false };
    case "no_contact":
      return {
        title: "Report sent",
        description: (counts
          ? "It now counts toward nearby routes."
          : "It was saved without a spot on the map, because no location in a city SafeStride covers came with it.")
          + " Add an emergency contact in your profile so reports can alert them.",
        warn: false,
      };
    case "alerts_off":
      return {
        title: "Report saved, contact not alerted",
        description: "Email alerts are switched off on this server, so call your emergency contact yourself if you need help.",
        warn: true,
      };
    case "limited":
      return {
        title: "Report saved, contact not alerted",
        description: "Your contact already got several alerts from SafeStride in the last hour, so no more email was sent. Call them yourself if you need help.",
        warn: true,
      };
    default:
      return {
        title: "Report saved, contact not alerted",
        description: "The alert email could not be sent, so call your emergency contact yourself if you need help.",
        warn: true,
      };
  }
}

/** Read the /alerts reply. Anything but a clear yes or no means unknown. */
export function emailAlertsOn(reply: unknown): boolean | null {
  const email = (reply && typeof reply === "object" ? reply : {}) as { email?: unknown };
  return typeof email.email === "boolean" ? email.email : null;
}

/** The backend keeps at most this many characters of a report. */
export const MAX_REPORT_CHARS = 2000;

/** Trim a typed report and cap it at the length the backend keeps. */
export function cleanReportText(raw: string): string {
  return raw.trim().slice(0, MAX_REPORT_CHARS).trim();
}
