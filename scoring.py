"""Deterministic RAG rules, independent of web and persistence layers."""
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

MILESTONE_STATUSES = ('Not Started', 'Delayed', 'Started On-Track', 'Started - Minor Issue', 'Started - Major Issue', 'Complete')
OVERDUE = 'System Change - Overdue'
CLOSED_STATUSES = ('Closed', 'Complete', 'Completed')


def is_closed(record):
    return record.get('status') in CLOSED_STATUSES

MILESTONE_RAG = {'Not Started': 'Green', 'Delayed': 'Amber', 'Started On-Track': 'Green',
                 'Started - Minor Issue': 'Amber', 'Started - Major Issue': 'Red', OVERDUE: 'Red', 'Complete': 'Green'}
SCORES = {'Green': 1, 'Amber': 2, 'Red': 3, 'Complete': 1}
DEFAULT_RULES = {'plan_red_pct': 20, 'plan_amber_pct': 80, 'risk_red_pct': 50, 'risk_amber_pct': 20,
                 'risk_red_min': 18, 'risk_amber_min': 11, 'plan_weight': 45, 'risk_weight': 20, 'action_weight': 10,
                 'grace_days': 3}


def risk_rag(impact, likelihood, rules):
    score = impact * likelihood
    return 'Red' if score >= rules['risk_red_min'] else 'Amber' if score >= rules['risk_amber_min'] else 'Green'


def counts(rags):
    rags = list(rags)
    return {c: rags.count(c) for c in ('Green', 'Amber', 'Red')}


def plan_rollup(milestones, rules):
    c = counts(m.get('rag',MILESTONE_RAG[m['status']]) for m in milestones)
    total = sum(c.values())
    if not total:
        return {'rag': None, 'counts': c, 'total': 0}
    rag = 'Red' if c['Red'] * 100 > rules['plan_red_pct'] * total else 'Amber' if (c['Red'] + c['Amber']) * 100 > rules['plan_amber_pct'] * total else 'Green'
    return {'rag': rag, 'counts': c, 'total': total}


def risk_rollup(risks, rules):
    c = counts(risk_rag(r['residual_impact'], r['residual_likelihood'], rules) for r in risks)
    total = sum(c.values())
    if not total:
        return {'rag': None, 'counts': c, 'total': 0}
    rag = 'Red' if c['Red'] * 100 > rules['risk_red_pct'] * total else 'Amber' if c['Amber'] * 100 > rules['risk_amber_pct'] * total else 'Green'
    return {'rag': rag, 'counts': c, 'total': total}


def action_rag(action, as_of):
    return 'Red' if not is_closed(action) and action['due_date'] < as_of.isoformat() else 'Green'


def individual_plan(milestones, period_ids):
    # period_ids is retained for callers; unfinished work never falls out of scope.
    if not milestones: return None
    unfinished=[m for m in milestones if m['status']!='Complete']
    if not unfinished: return 'Complete'
    rags=[m.get('rag',MILESTONE_RAG[m['status']]) for m in unfinished]
    valid=[r for r in rags if r is not None]
    rag=max(valid,key=SCORES.get) if valid else None
    if any(r is None for r in rags) and rag!='Red': return 'Amber'
    if rag=='Green' and all(m['status']=='Not Started' for m in unfinished): return None
    return rag


def overall_rag(plan, risk, action, rules):
    parts = [('Plans', plan, rules['plan_weight']), ('Risks', risk, rules['risk_weight']), ('Actions', action, rules['action_weight'])]
    total_weight = sum(p[2] for p in parts)
    # Empty categories are explicitly unscored, never silently treated as green.
    if any(rag is None for _, rag, _ in parts):
        return {'rag': None, 'score': None, 'raw': None, 'weights': {name: weight / total_weight for name, _, weight in parts}, 'missing': [name for name, rag, _ in parts if rag is None]}
    raw = sum(Decimal(SCORES[rag]) * Decimal(weight) for _, rag, weight in parts) / Decimal(total_weight)
    score = int(raw.quantize(Decimal('1'), rounding=ROUND_HALF_UP))
    return {'rag': {1: 'Green', 2: 'Amber', 3: 'Red'}[score], 'score': score, 'raw': float(raw), 'weights': {name: weight / total_weight for name, _, weight in parts}, 'missing': []}


def overdue_milestone(milestone, period, today, grace_days=3):
    return bool(period and milestone['status'] != 'Complete' and today > date.fromisoformat(period['end']) + timedelta(days=grace_days))
