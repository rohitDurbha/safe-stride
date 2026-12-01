export interface HotspotProperties {
  intensity?: number;
  type?: string;
  count?: number;
}

/** Turn a crime type such as FELONY_ASSAULT into "Felony assault". */
export function readableType(type: string | undefined): string {
  if (!type || type === 'UNKNOWN') return 'Reported incident';
  const lower = type.replace(/_/g, ' ').toLowerCase();
  return lower.charAt(0).toUpperCase() + lower.slice(1);
}

/**
 * Popup text for one heatmap point. Crime hotspots carry how many crimes the
 * area holds and the most common one, while a community report is a single
 * incident and only has its type.
 */
export function hotspotLabel(properties: HotspotProperties | undefined): string {
  const type = readableType(properties?.type);
  const count = Number(properties?.count);
  if (!Number.isInteger(count) || count < 1) return type;
  if (count === 1) return `1 crime reported here (${type.toLowerCase()})`;
  return `${count.toLocaleString('en-US')} crimes reported here, mostly ${type.toLowerCase()}`;
}
