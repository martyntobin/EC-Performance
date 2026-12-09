# Railway reference data

Rail-location source: Network Rail and GB Railway Data Ltd, distributed by
[Raileasy UK](https://github.com/raileasyuk/railway-gis-data).
The TIPLOC export is dated **1 December 2025**. This is a reference snapshot,
not a complete or live inventory of every railway asset or signal.

Railway geometry: Network Rail reference lines (Open Government Licence v3),
with Raileasy UK corrections, distributed under CC BY-SA 4.0.
Locations and adapted geometry are licensed under **CC BY-SA 4.0** (LICENSE.txt).
Contains public sector information licensed under the Open Government Licence v3.0.
No endorsement by these organisations is implied.

Adaptations: bus locations and coordinates outside the GB map extent excluded;
TIPLOC coordinates reconciled with the source's corrected CSV; coordinates rounded;
railway lines simplified for display. Lines are a reference overlay, not operational
track diagrams. Portal records and manual pin positions are separate from this data.

Source files: `rail-map/tiplocs.json`, `rail-map/filtered_tiplocs.csv`,
`rail-map/track only.geojson`. Retrieved 9 December 2026.
To refresh, review the source dates and run `tools/build_rail_catalogue.py` with the
new source files; validate the resulting locations before deployment.

Background map: © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright).
Tiles are requested only for interactive map views and use the browser's normal cache.
No portal titles, owners, comments or headcodes are sent to the tile provider.
