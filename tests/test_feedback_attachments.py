import io
import re
import zipfile
from datetime import timedelta
from unittest.mock import patch

import pytest
from pymongo.errors import PyMongoError
from werkzeug.datastructures import FileStorage

from app import create_app
from feedback import now
from feedback_attachments import validate_uploads, MAX_FILE_BYTES, MAX_TOTAL_BYTES, MAX_REQUEST_BYTES
from test_accounts import env, get, post, BASE
from test_feedback import owner, PUBLIC, public_get, public_post, submit

PDF = b'%PDF-1.7\n1 0 obj<</Type/Catalog>>endobj\n%%EOF\n'
PNG = bytes.fromhex('89504e470d0a1a0a') + b'fixture image bytes'


def file(data=PDF, name='evidence.pdf', mimetype='application/pdf'):
    return io.BytesIO(data), name, mimetype


def submission(app, **data):
    app.config.update(FEEDBACK_PUBLIC_ENABLED=True, FEEDBACK_BASE_URL=PUBLIC)
    client = app.test_client()
    page = public_get(client)
    token = re.search(rb'name="submission" value="([^"]+)"', page.data)[1].decode()
    values = {'submission':token, 'title':'Dispatch evidence', 'body':'Details and supporting evidence',
              'name':'', 'email':'', 'response_requested':'', **data}
    response = public_post(client, '/feedback', values)
    return client, response, token


def storage(data, name):
    return FileStorage(io.BytesIO(data), filename=name)


def office(extension='docx', extra=None):
    main, kind = {'docx':('word/document.xml','wordprocessingml.document.main+xml'),
                  'xlsx':('xl/workbook.xml','spreadsheetml.sheet.main+xml'),
                  'pptx':('ppt/presentation.xml','presentationml.presentation.main+xml')}[extension]
    out=io.BytesIO()
    with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml','<Types><Override ContentType="application/vnd.openxmlformats-officedocument.'+kind+'"/></Types>')
        archive.writestr(main,'<document>Fixture content</document>')
        for name,data in (extra or {}).items(): archive.writestr(name,data)
    return out.getvalue()


def test_submission_stores_files_privately_and_survives_app_restart(env):
    app,db=env;admin=owner(app)
    client,response,fid=submission(app,attachments=[file(),file(PNG,'platform.png','image/png')])
    assert response.status_code==303,response.text
    case=db.feedback_cases.find_one({'_id':fid})
    assert len(case['attachments'])==2
    assert all('data' not in item for item in case['attachments'])
    assert 'data' not in case
    assert db.feedback_attachments.count_documents({})==2
    assert db.feedback_mail.count_documents({})==0
    for item,data in zip(case['attachments'],[PDF,PNG]):
        public_path='/feedback/attachments/'+item['id']
        staff_path='/planning/feedback/'+fid+'/attachments/'+item['id']
        for response in [public_get(client,public_path),get(admin,staff_path)]:
            assert response.status_code==200 and response.data==data
            assert response.mimetype=='application/octet-stream'
            assert response.headers['Content-Disposition'].startswith('attachment;')
            assert response.headers['X-Content-Type-Options']=='nosniff'
            assert response.headers['Cache-Control']=='no-store'
        assert public_path in public_get(client,'/feedback/track').text
        assert staff_path in get(admin,'/planning/feedback/'+fid).text
    # A new app process uses the same database, not a temporary upload directory.
    fresh=create_app(dict(app.config),db)
    fresh_client=fresh.test_client()
    token=app.extensions['feedback'].token(case)
    assert public_post(fresh_client,'/feedback/unlock',{'token':token},form='/feedback/track').status_code==303
    assert public_get(fresh_client,'/feedback/attachments/'+case['attachments'][0]['id']).data==PDF


def test_attachment_download_requires_case_access_or_feedback_approval(env):
    app,db=env;admin=owner(app)
    client,response,fid=submission(app,attachments=file())
    item=db.feedback_cases.find_one({'_id':fid})['attachments'][0]
    path='/feedback/attachments/'+item['id']
    staff='/planning/feedback/'+fid+'/attachments/'+item['id']
    assert public_get(app.test_client(),path).status_code==404
    other,_,_=submission(app)
    assert public_get(other,path).status_code==404
    assert public_get(client,staff).status_code==404  # Staff routes are absent on public host.
    db.users.update_one({'owner':True},{'$set':{'performance_feedback_approval':False}})
    assert get(admin,staff).status_code==403
    db.users.update_one({'owner':True},{'$set':{'performance_feedback_approval':True}})
    assert get(admin,staff.replace(fid,'unknown-case')).status_code==404
    db.feedback_cases.update_one({'_id':fid},{'$set':{'access_expires':now()-timedelta(seconds=1)}})
    assert public_get(client,path).status_code==404
    assert get(admin,staff).status_code==200
    db.feedback_cases.update_one({'_id':fid},{'$set':{'deleted':True}})
    assert public_get(client,path).status_code==404 and get(admin,staff).status_code==404


def test_retry_cannot_replace_files_or_duplicate_storage(env):
    app,db=env;owner(app)
    client,response,fid=submission(app,attachments=file())
    before=db.feedback_cases.find_one({'_id':fid})
    repeated=public_post(client,'/feedback',{'submission':fid,'title':'Retry','body':'Retry',
        'attachments':file(b'malicious replacement','changed.exe','application/x-msdownload')})
    assert repeated.status_code==303
    assert db.feedback_cases.find_one({'_id':fid})==before
    assert db.feedback_attachments.count_documents({})==1


def test_further_details_uploads_are_linked_and_idempotent(env):
    app,db=env;admin=owner(app)
    client,case=submit(app,db,response_requested='')
    page=public_get(client,'/feedback/track')
    mid=re.search(rb'name="message_id" value="([^"]+)"',page.data)[1].decode()
    values={'message_id':mid,'body':'A photo of the issue','attachments':file(PNG,'signal.png','image/png')}
    response=public_post(client,'/feedback/track',values,form='/feedback/track')
    assert response.status_code==303
    message=db.feedback_messages.find_one({'feedback_id':case['_id']})
    item=message['attachments'][0]
    assert public_get(client,'/feedback/attachments/'+item['id']).data==PNG
    assert 'signal.png' in public_get(client,'/feedback/track').text
    assert 'signal.png' in get(admin,'/planning/feedback/'+case['_id']).text
    repeated=public_post(client,'/feedback/track',{'message_id':mid,'body':'Retry','attachments':file()},form='/feedback/track')
    assert repeated.status_code==303 and db.feedback_attachments.count_documents({})==1
    assert db.feedback_messages.count_documents({})==1
    saved=db.feedback_cases.find_one({'_id':case['_id']})
    assert saved['new_details'] and saved['history'][-1]['action']=='Further details received'


@pytest.mark.parametrize('data,name',[
    (b'<svg onload="alert(1)"></svg>','picture.svg'),
    (b'<script>alert(1)</script>','page.html'),
    (b'MZ executable','fake.pdf'),
    (b'MZ executable','fake.png'),
    (b'','empty.pdf'),
    (b'not an office document','fake.docx'),
    (office(extra={'word/vbaProject.bin':b'macro'}),'macro.docx'),
    (office(extra={'word/embeddings/oleObject1.bin':b'object'}),'embedded.docx'),
    (office(extra={'large.xml':b'A'*(2*1024*1024)}),'bomb.docx'),
])
def test_rejects_unsupported_or_disguised_files_without_saving_anything(env,data,name):
    app,db=env;owner(app)
    client,response,fid=submission(app,attachments=[file(),file(data,name,'application/pdf')])
    assert response.status_code==400
    assert db.feedback_cases.count_documents({})==0
    assert db.feedback_attachments.count_documents({})==0
    assert db.feedback_mail.count_documents({})==0
    assert 'Details and supporting evidence' in response.text
    assert 'Please select your attachments again' in response.text


@pytest.mark.parametrize('extension',['docx','xlsx','pptx'])
def test_accepts_modern_office_files(extension):
    assert validate_uploads([storage(office(extension),'evidence.'+extension)])[0]['name']=='evidence.'+extension


@pytest.mark.parametrize('data,name',[
    (b'\xff\xd8\xff\xe0fixture','picture.jpg'),(PNG,'picture.png'),
    (b'GIF89afixture','picture.gif'),(b'RIFF\x10\x00\x00\x00WEBPfixture','picture.webp'),
    (b'\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1','phone.heic'),
    (b'\x00\x00\x00\x18ftypavif\x00\x00\x00\x00avif','phone.avif'),
    (b'Notes and evidence','notes.txt'),(b'train,location\n1S11,KGX','trains.csv'),
])
def test_accepts_images_text_and_csv(data,name):
    assert validate_uploads([storage(data,name)])[0]['data']==data


def test_count_and_size_limits_and_safe_filename():
    with pytest.raises(ValueError,match='no more than 5'):
        validate_uploads([storage(PDF,f'{i}.pdf') for i in range(6)])
    with pytest.raises(ValueError,match='exceeds 10 MB'):
        validate_uploads([storage(b'x'*(MAX_FILE_BYTES+1),'large.txt')])
    with pytest.raises(ValueError,match='20 MB in total'):
        validate_uploads([storage(b'x'*MAX_FILE_BYTES,'first.txt'),storage(b'x'*MAX_FILE_BYTES,'second.txt'),storage(b'x','third.txt')])
    result=validate_uploads([storage(PDF,'../../my evidence.pdf')])
    assert result[0]['name']=='my_evidence.pdf'


def test_request_limit_is_feedback_only_and_oversize_shows_clear_recovery(env):
    app,db=env;owner(app)
    client,response,fid=submission(app,attachments=file(b'x'*40000,'large.txt','text/plain'))
    assert response.status_code==303  # Above the portal's normal 32 KB limit.
    client,response,fid=submission(app,attachments=file(b'x'*(MAX_REQUEST_BYTES+1),'huge.txt','text/plain'))
    assert response.status_code==413
    assert 'Attachments too large' in response.text and 'Back to my form' in response.text
    assert db.feedback_cases.count_documents({})==1
    assert client.post('/login',base_url=BASE,data={'email':'x'*40000}).status_code==413
    rejected=db.security_events.find_one({'action':'Sign in'})
    assert rejected['outcome']=='Rejected' and rejected['http_status']==413 and rejected['submitted_address']==''


@pytest.mark.parametrize('suffix',['/investigate','/reply'])
def test_staff_oversize_upload_returns_to_case_without_saving(env,suffix):
    app,db=env;admin=owner(app)
    _,case=submit(app,db,response_requested='')
    path='/planning/feedback/'+case['_id']
    result=post(admin,path+suffix,{'attachments':file(b'x'*(MAX_REQUEST_BYTES+1),'huge.txt','text/plain')},form=path)
    assert result.status_code==413
    assert 'Attachments too large' in result.text and 'href="'+path+'"' in result.text
    assert db.feedback_cases.find_one({'_id':case['_id']})['status']=='Received'
    assert db.feedback_attachments.count_documents({})==0
    assert db.feedback_messages.count_documents({})==0


def test_invalid_csrf_upload_is_never_stored_and_entries_survive(env):
    app,db=env;owner(app)
    app.config.update(FEEDBACK_PUBLIC_ENABLED=True,FEEDBACK_BASE_URL=PUBLIC)
    client=app.test_client();page=public_get(client)
    token=re.search(rb'name="submission" value="([^"]+)"',page.data)[1].decode()
    response=client.post('/feedback',base_url=PUBLIC,headers={'Referer':PUBLIC+'/feedback'},
        data={'csrf_token':'expired','submission':token,'title':'Keep title','body':'Keep body','attachments':file()})
    assert response.status_code==400 and 'Keep title' in response.text and 'Keep body' in response.text
    assert 'Please select your attachments again' in response.text
    assert db.feedback_attachments.count_documents({})==db.feedback_cases.count_documents({})==0


def test_storage_failure_does_not_publish_partial_case_or_send_acknowledgement(env):
    app,db=env;owner(app)
    with patch.object(db.feedback_attachments,'update_one',side_effect=PyMongoError('fixture failure')):
        _,response,_=submission(app,attachments=file())
    assert response.status_code==503
    assert db.feedback_cases.count_documents({})==db.feedback_mail.count_documents({})==0


def test_uncommitted_attachment_is_not_downloadable(env):
    app,db=env;admin=owner(app)
    client,case=submit(app,db,response_requested='')
    db.feedback_attachments.insert_one({'_id':'staged','feedback_id':case['_id'],'name':'staged.pdf','data':PDF})
    assert public_get(client,'/feedback/attachments/staged').status_code==404
    assert get(admin,'/planning/feedback/'+case['_id']+'/attachments/staged').status_code==404


def test_create_buttons_are_at_top_once_with_existing_behaviour(env):
    app,db=env;admin=owner(app)
    _,case=submit(app,db)
    page=get(admin,'/planning/feedback/'+case['_id']).text
    assert page.index('Create follow-up work')<page.index('Submitted feedback')<page.index('Follow-up work')
    for label in ['Create action','Create risk','Create problem statement']:
        assert page.count(label)==1
    db.feedback_cases.update_one({'_id':case['_id']},{'$set':{'status':'Closed'}})
    assert 'Create follow-up work' not in get(admin,'/planning/feedback/'+case['_id']).text
