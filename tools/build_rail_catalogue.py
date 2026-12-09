"""Build redistributable reference data from the documented source snapshot.

Usage: python tools/build_rail_catalogue.py /path/to/source-directory
Requires shapely for build-time line simplification; no runtime dependency.
The directory must contain tiplocs.json, filtered_tiplocs.csv and track only.geojson
from raileasyuk/railway-gis-data. Never use operational portal data here.
"""
import csv
import json
import sys
from pathlib import Path
from shapely.geometry import shape, mapping

root=Path(__file__).resolve().parents[1]
source=Path(sys.argv[1])
raw=json.loads((source/'tiplocs.json').read_text())
corrected={r['tiploc']:(float(r['lat']),float(r['lon'])) for r in csv.DictReader((source/'filtered_tiplocs.csv').open())}
locations={}
for row in raw['Tiplocs']:
    if 'BUS' in row.get('Codes',[]): continue
    lat,lon=corrected.get(row['Tiploc'],(row.get('Latitude'),row.get('Longitude')))
    if not isinstance(lat,(float,int)) or not isinstance(lon,(float,int)) or not (49<=lat<=61.5 and -9<=lon<=3): continue
    locations[row['Tiploc']]={'id':row['Tiploc'],'name':row['Name'],'lat':round(lat,6),'lon':round(lon,6),'crs':(row.get('Details') or {}).get('CRS') or ''}
out={'source_date':raw['ExportDate'],'locations':sorted(locations.values(),key=lambda r:r['name'])}
(root/'data/rail_locations.json').write_text(json.dumps(out,ensure_ascii=False,separators=(',',':'))+'\n')
lines=json.loads((source/'track only.geojson').read_text())
def rounded(value):
    if isinstance(value,(list,tuple)): return [rounded(v) for v in value]
    return round(value,5) if isinstance(value,float) else value
features=[{'type':'Feature','properties':{},'geometry':rounded_geometry} for feature in lines['features']
          for geometry in [mapping(shape(feature['geometry']).simplify(0.00015,preserve_topology=True))]
          for rounded_geometry in [{'type':geometry['type'],'coordinates':rounded(geometry['coordinates'])}]]
(root/'static/rail/lines.geojson').write_text(json.dumps({'type':'FeatureCollection','features':features},separators=(',',':'))+'\n')
print(f'{len(locations)} rail locations; {len(features)} railway line features')
