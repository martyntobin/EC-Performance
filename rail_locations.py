"""Local rail-location catalogue and validated, explicit map positions."""
import json
import math
from functools import lru_cache
from pathlib import Path

LOCATION_FIELDS = ('location_mode','location_id','location_detail','location_latitude','location_longitude','location_source')


def valid_coordinates(lat, lon):
    return (isinstance(lat,(int,float)) and not isinstance(lat,bool) and math.isfinite(lat) and 49 <= lat <= 61.5
            and isinstance(lon,(int,float)) and not isinstance(lon,bool) and math.isfinite(lon) and -9 <= lon <= 3)


@lru_cache(maxsize=1)
def catalogue():
    data=json.loads((Path(__file__).parent/'data/rail_locations.json').read_text())
    return {r['id']:r for r in data['locations']}


def search_locations(query, limit=40):
    query=query.strip().casefold()[:100]
    if len(query)<2: return []
    words=query.split()
    matches=[r for r in catalogue().values() if all(word in (r['name']+' '+r['id']+' '+r.get('crs','')).casefold() for word in words)]
    return sorted(matches,key=lambda r:(0 if query in (r['id'].casefold(),r.get('crs','').casefold()) else 1,
                                        not r['name'].casefold().startswith(query),r['name']))[:limit]


def location_payload(form, previous=None):
    previous=previous or {}
    name=form.get('location_detail',previous.get('location_detail','')).strip()
    if len(name)>300: raise ValueError('Specific location must be 300 characters or fewer.')
    # Older forms and API clients must retain their existing location when omitted.
    if 'location_mode' not in form:
        if name==previous.get('location_detail',''):
            return {k:previous[k] for k in LOCATION_FIELDS if k in previous} | {'location_detail':name}
        return dict(location_detail=name,location_mode='manual' if name else '',location_id='',
                    location_latitude=None,location_longitude=None,location_source='')
    mode=form.get('location_mode','')
    blank=dict(location_mode=mode,location_id='',location_detail='',location_latitude=None,location_longitude=None,location_source='')
    if not mode: return blank
    if mode=='catalogue':
        chosen=catalogue().get(form.get('location_id',''))
        if not chosen: raise ValueError('Search for and select a rail location, or choose a manual location.')
        return dict(location_mode=mode,location_id=chosen['id'],location_detail=chosen['name'],
                    location_latitude=chosen.get('lat'),location_longitude=chosen.get('lon'),location_source='GB rail directory · 2025-12-01')
    if mode!='manual': raise ValueError('Choose a valid location method.')
    if not name: raise ValueError('Give the manual location a name.')
    lat,lon=form.get('location_latitude',''),form.get('location_longitude','')
    if not lat and not lon: return {**blank,'location_detail':name}
    try: lat,lon=float(lat),float(lon)
    except (ValueError,TypeError): raise ValueError('Set a valid map pin or enter both latitude and longitude.')
    if not valid_coordinates(lat,lon): raise ValueError('Choose a location within the GB rail map.')
    return {**blank,'location_detail':name,'location_latitude':round(lat,6),'location_longitude':round(lon,6),'location_source':'User-selected map pin'}
