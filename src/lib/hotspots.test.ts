import { describe, expect, it } from 'vitest';
import { hotspotLabel, readableType } from './hotspots';

describe('readableType', () => {
  it('turns crime codes into plain words', () => {
    expect(readableType('FELONY_ASSAULT')).toBe('Felony assault');
    expect(readableType('PETTY THEFT')).toBe('Petty theft');
  });

  it('falls back for missing or unknown types', () => {
    expect(readableType(undefined)).toBe('Reported incident');
    expect(readableType('UNKNOWN')).toBe('Reported incident');
  });
});

describe('hotspotLabel', () => {
  it('says how many crimes a hotspot holds and the most common one', () => {
    expect(hotspotLabel({ type: 'PETTY THEFT', count: 91, intensity: 1 })).toBe(
      '91 crimes reported here, mostly petty theft',
    );
    expect(hotspotLabel({ type: 'ROBBERY', count: 1200 })).toBe(
      '1,200 crimes reported here, mostly robbery',
    );
    expect(hotspotLabel({ type: 'ROBBERY', count: 1 })).toBe('1 crime reported here (robbery)');
  });

  it('shows only the type for a single community report', () => {
    expect(hotspotLabel({ type: 'ROBBERY', intensity: 0.9 })).toBe('Robbery');
    expect(hotspotLabel({ type: 'ROBBERY', count: 0 })).toBe('Robbery');
    expect(hotspotLabel(undefined)).toBe('Reported incident');
  });
});
