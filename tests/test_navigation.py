from html import unescape
import re
from urllib.parse import parse_qs, urlsplit

from navigation import local_path
from test_accounts import env, owner, get, post, BASE
from test_planning import create, MEMBERSHIP


def link(html, label):
    return unescape(re.search(r'<a[^>]*href="([^"]+)"[^>]*>' + re.escape(label) + r'</a>', html)[1])


def address(url):
    parts = urlsplit(url)
    return parts.path, parse_qs(parts.query)


def breadcrumb(html):
    return re.search(r'<nav class="breadcrumb".*?</nav>', html, re.S)[0]


def test_filtered_list_parent_child_and_edit_keep_the_source(env):
    app, db = env; client = owner(app)
    plan = create(client, db, 'plan', title='Route plan')
    milestone = create(client, db, 'milestone', title='Delivery step', plan_id=plan['_id'], period_id='2027-P13', status='Not Started')
    source = '/planning/plan?view=all&q=Route&org_id=org-network-rail&page=1'
    html = get(client, source).text
    detail = link(html, 'Route plan')
    assert parse_qs(urlsplit(detail).query)['return_to'] == [source]
    html = get(client, detail).text
    assert 'Plans' in breadcrumb(html) and plan['reference'] in breadcrumb(html)
    assert link(html, 'Back to Plans') == source
    child = link(html, 'Delivery step')
    child_html = get(client, child).text
    crumbs = breadcrumb(child_html)
    assert crumbs.index('Plans') < crumbs.index(plan['reference']) < crumbs.index(milestone['reference'])
    assert address(link(child_html, 'Back to '+plan['reference'])) == address(detail)
    edit = link(html, 'Edit plan')
    edit_html = get(client, edit).text
    assert address(link(edit_html, 'Cancel')) == address(detail)
    response = post(client, edit, {'title': 'Updated route plan', **MEMBERSHIP, 'revision': plan['revision']})
    assert response.status_code == 303
    assert parse_qs(urlsplit(response.location).query)['return_to'] == [source]
    assert link(get(client, response.location).text, 'Back to Plans') == source


def test_overview_route_and_quick_view_sources(env):
    app, db = env; client = owner(app)
    plan = create(client, db, 'plan', title='Scotland plan')
    rid = plan['_id']
    for source, label in [('/workspace', 'Overview'), ('/planning/route-overview?area=Scotland&type=plan', 'Route overview')]:
        response = client.get('/planning/record/' + rid, base_url=BASE, headers={'Referer': BASE + source})
        assert link(response.text, 'Back to ' + label) == source
    quick = client.get('/planning/record/' + rid + '/quick/notes?fragment=1&return_to=%2Fplanning%2Fplan%3Fview%3Dall', base_url=BASE)
    full = link(quick.text, 'Open full plan')
    assert parse_qs(urlsplit(full).query)['return_to'] == ['/planning/plan?view=all']


def test_direct_link_fallback_and_untrusted_returns(env):
    app, db = env; client = owner(app)
    plan = create(client, db, 'plan', title='Safe plan')
    path = '/planning/record/' + plan['_id']
    for source in ['https://evil.example/path', '//evil.example/path', '/logout', '/planning/record/x/archive', '/login?next=https://evil.example']:
        html = client.get(path, query_string={'return_to': source}, base_url=BASE).text
        assert link(html, 'Back to My plans') == '/planning/plan'
        assert 'evil.example' not in breadcrumb(html)
    with app.test_request_context(base_url=BASE):
        for source in ['//evil.example', '/\\evil.example', 'javascript:alert(1)', '/workspace\r\nLocation: x']:
            assert local_path(source) is None
        assert local_path(BASE + '/planning/plan?view=all&page=2') == '/planning/plan?view=all&page=2'
        assert local_path('/planning/plan?token=private&view=all') == '/planning/plan?view=all'


def test_stale_source_and_breadcrumb_titles_are_safe(env):
    app, db = env; client = owner(app)
    plan = create(client, db, 'plan', title='<script>alert(1)</script>')
    html = client.get('/planning/record/' + plan['_id'], query_string={'return_to': '/planning/record/missing'}, base_url=BASE).text
    assert link(html, 'Back to My plans') == '/planning/plan'
    assert '<script>alert(1)</script>' not in breadcrumb(html)
    assert plan['reference'] in breadcrumb(html) and 'script' not in breadcrumb(html)
    assert '&lt;script&gt;' in html
