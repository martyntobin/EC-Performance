"""Editable region labels with stable keys so renaming does not orphan records."""
from problem_statements import LDG_AREAS

DEFAULT_REGIONS = [
    {'key':LDG_AREAS[0], 'name':'South', 'boundaries':'King’s Cross–Stoke'},
    {'key':LDG_AREAS[1], 'name':'Central', 'boundaries':'Stoke–Heck/Adwick'},
    {'key':LDG_AREAS[2], 'name':'North', 'boundaries':'Heck/Adwick–Berwick upon Tweed'},
    {'key':LDG_AREAS[3], 'name':'Scotland', 'boundaries':'Berwick upon Tweed and north'},
]


def region_document(db):
    return db.planning_settings.find_one({'_id':'performance-regions'}) or {'values':DEFAULT_REGIONS, 'revision':1}


def region_labels(db):
    return {**{r['key']:f"{r['name']} ({r['boundaries']})" for r in region_document(db)['values']}, 'Whole Route':'Whole route'}
