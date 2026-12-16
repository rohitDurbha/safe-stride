import { useEffect } from 'react';
import L from 'leaflet';
import { toast } from '@/hooks/use-toast';
import { apiUrl } from '@/lib/api';
import { hotspotLabel, type HotspotProperties } from '@/lib/hotspots';
import type { CityKey } from '@/lib/cities';
import { cssColor, type ColorScheme } from '@/lib/theme';

interface HeatmapLayerProps {
  map: L.Map;
  scheme: ColorScheme;
  city: CityKey;
  /** Goes up when a report is sent, so the new point shows without a reload. */
  reportsSent: number;
}

interface HeatmapPoint {
  geometry?: { coordinates?: [number, number] };
  properties?: HotspotProperties;
}

/**
 * Incident hotspots as soft monochrome circles. The backend counts every
 * crime in the dataset per block sized cell, so darker and larger means more
 * crimes nearby. Recent community reports are drawn as single points. The
 * points are fetched once per city and again after each report sent from here.
 */
const HeatmapLayer = ({ map, scheme, city, reportsSent }: HeatmapLayerProps) => {
  useEffect(() => {
    const group = L.layerGroup().addTo(map);
    const controller = new AbortController();
    const ink = cssColor('--heat', scheme === 'dark' ? '#ffffff' : '#111111');

    fetch(apiUrl(`/heatmap_data?city=${city}`), { signal: controller.signal })
      .then((res) => {
        if (!res.ok) throw new Error(`heatmap_data returned HTTP ${res.status}`);
        return res.json();
      })
      .then((points: HeatmapPoint[]) => {
        if (!Array.isArray(points)) return;
        points.forEach((point) => {
          const [lon, lat] = point.geometry?.coordinates ?? [];
          if (!Number.isFinite(lat) || !Number.isFinite(lon)) return;
          const intensity = Math.min(1, Math.max(0, Number(point.properties?.intensity) || 0));
          L.circleMarker([lat, lon], {
            radius: 10 + intensity * 16,
            stroke: false,
            fillColor: ink,
            fillOpacity: 0.08 + intensity * 0.22,
          })
            .bindPopup(hotspotLabel(point.properties))
            .addTo(group);
        });
      })
      .catch((error) => {
        if (controller.signal.aborted) return;
        console.error('Error fetching heatmap data:', error);
        toast({
          variant: 'destructive',
          title: 'Heatmap unavailable',
          description: 'Could not load incident hotspots right now.',
        });
      });

    return () => {
      controller.abort();
      group.remove();
    };
  }, [map, scheme, city, reportsSent]);

  return null;
};

export default HeatmapLayer;
