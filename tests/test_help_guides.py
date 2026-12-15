from pathlib import Path
from xml.etree import ElementTree

from test_accounts import BASE, env, get, owner
from test_meeting_access import colleague


def test_access_help_is_available_before_sign_in(env):
    app, _ = env
    client = app.test_client()
    page = get(client, '/help')
    assert page.status_code == 200
    assert 'Getting_access.pdf' in page.text and 'Portal_process_chart' not in page.text
    assert '/forgot' in page.text and '/register' in page.text
    guide = get(client, '/help/guides/Getting_access.pdf')
    assert guide.status_code == 200 and guide.mimetype == 'application/pdf'
    assert guide.data.startswith(b'%PDF-') and guide.headers['Content-Disposition'].startswith('inline')
    for name in ['Portal_process_chart.pdf', 'Portal_process_chart.drawio']:
        response = get(client, '/help/guides/' + name)
        assert response.status_code == 302 and response.location == '/login'
    assert get(client, '/help/guides/app.py').status_code == 404


def test_help_links_and_downloads_for_signed_in_viewers(env):
    app, db = env
    owner(app)
    client, _ = colleague(app, db, role='viewer')
    assert 'href="/help"' in get(client, '/workspace').text
    page = get(client, '/help')
    assert page.status_code == 200 and 'aria-current="page">Help</strong>' in page.text
    assert 'from a problem statement' in page.text and 'sketch template' in page.text
    for name in ['Getting_access.pdf', 'Portal_process_chart.pdf', 'Portal_process_chart.drawio']:
        path = '/help/guides/' + name
        assert f'href="{path}"' in page.text
        response = get(client, path)
        assert response.status_code == 200
        assert response.data == (Path(app.root_path) / 'help_guides' / name).read_bytes()
        assert response.headers['Cache-Control'] == 'no-store'
        if name.endswith('.pdf'):
            assert response.mimetype == 'application/pdf' and response.data.startswith(b'%PDF-')
            assert response.headers['Content-Disposition'].startswith('inline')
            response = get(client, path + '?download=1')
        else:
            assert len(ElementTree.fromstring(response.data).findall('diagram')) == 6
        assert response.headers['Content-Disposition'] == f'attachment; filename={name}'


def test_golden_rules_access_help_links_to_portal_registration(env):
    app, _ = env
    client = app.test_client()
    host = 'https://gr.ecperformance.co.uk'
    assert BASE + '/register' in client.get('/help', base_url=host).text
    assert client.get('/register', base_url=host).status_code == 404
    assert client.get('/help/guides/Getting_access.pdf', base_url=host).status_code == 200
