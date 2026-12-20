import copy
import json

import pytest


@pytest.mark.parametrize('manuscript', [True, False])
def test_pipeline_review_token_only_applies_when_copying_translation(monkeypatch, manuscript):
    import asyncio
    from types import SimpleNamespace
    from fastapi import HTTPException
    from app.api import pipeline as api
    from app.services.translation_review_service import TranslationReviewConflict
    task = dict(task_id='t', dubbing_documents={'en': {'path': 'saved.json'}} if manuscript else {})
    monkeypatch.setattr(api.history_manager, 'get_task', lambda key: task)
    monkeypatch.setattr(api, 'resolve_tts_route', lambda *args: SimpleNamespace(provider_id='fixture'))
    monkeypatch.setattr(api.pipeline_service, 'is_busy', lambda key: False)
    monkeypatch.setattr(api, 'translation_busy', lambda key: False)
    starts = []
    monkeypatch.setattr(api.pipeline_service, 'start', lambda *args, **kwargs: starts.append(args))
    def reject(*args):
        raise TranslationReviewConflict('old review')
    monkeypatch.setattr(api.TranslationReviewService, 'approve', reject)
    request = api.PipelineRequest(task_id='t', target_lang='en', review_id='stale')
    assert asyncio.run(api.start_pipeline(request))['status'] == 'started'
    assert starts

from app.services.dubbing_documents import Documents, DocumentConflict


class History:
    def __init__(self, task):
        self.task = task

    def get_task(self, key):
        return copy.deepcopy(self.task)

    def compare_and_update_task(self, key, revision, changes):
        if self.task.get("state_revision", 0) != revision:
            return False
        self.task.update(changes, state_revision=revision + 1)
        return self.get_task(key)


@pytest.mark.parametrize('edit', [dict(target_text='edited'), dict(source_text='source edited'), dict(start=0.1, end=1.9)])
def test_original_edit_refreshes_review_atomically_without_touching_draft(tmp_path, edit):
    from app.services.translation_review_service import TranslationReviewService, TranslationReviewConflict
    paths = {}
    for language in ('source', 'en', 'fr'):
        path = tmp_path / (language + '.json')
        path.write_text(json.dumps({'segments': [dict(start=0, end=2, text=language)]}))
        paths[language] = str(path)
    history = History(dict(task_id='t', transcription_path=paths['source'], target_lang='en', translations={k:v for k,v in paths.items() if k != 'source'}))
    reviews = TranslationReviewService(history)
    docs = Documents(history, tmp_path)
    docs.ensure('t', 'en')
    old = {lang: reviews.request('t', lang) for lang in ('en', 'fr')}
    manuscript = copy.deepcopy(history.task['dubbing_documents'])
    before = history.task['state_revision']
    view = docs.read('t', 'en', 'translation')
    docs.save('t', 'en', 'translation', view['revision'], [dict(index=0, **edit)])
    assert history.task['state_revision'] == before + 1
    assert history.task['dubbing_documents'] == manuscript
    affected = ('en', 'fr') if 'source_text' in edit or 'start' in edit else ('en',)
    for lang in affected:
        with pytest.raises(TranslationReviewConflict):
            reviews.approve('t', lang, old[lang]['review_id'])
        fresh = history.task['translation_reviews'][lang]
        assert fresh['status'] == 'pending'
        reviews.approve('t', lang, fresh['review_id'])
        assert reviews.is_approved('t', lang)
    if affected == ('en',):
        assert history.task['translation_reviews']['fr'] == old['fr']


@pytest.mark.parametrize('reset', [True, False])
def test_new_manuscript_cannot_resurrect_audio_without_bound_timing(tmp_path, reset):
    path = tmp_path / 'en.json'
    path.write_text(json.dumps({'segments': [{'start': 1, 'end': 3, 'text': 'hello'}]}))
    service = Documents(History({'task_id': 't', 'translations': {'en': str(path)}}), tmp_path)
    run = service.begin_generation('t', 'en', {})
    audio = tmp_path / 'a.wav'
    audio.write_bytes(b'fixture')
    service.publish_generation('t', 'en', run, audio=audio, rows=[dict(index=0, start=1.2, end=2.5)])
    view = service.read('t', 'en', 'dubbing')
    if reset:
        view = service.from_translation('t', 'en', view['revision'])
    else:
        view = service.save('t', 'en', 'dubbing', view['revision'], [dict(index=0, target_text='changed')])
        view = service.save('t', 'en', 'dubbing', view['revision'], [dict(index=0, target_text='hello')])
    assert view['audio_status'] == 'stale'
    assert audio.exists()
    assert service.state(service.task('t'), 'en')['versions']


def test_source_only_combined_save_has_no_phantom_translation(tmp_path):
    path = tmp_path / 'source.json'
    path.write_text(json.dumps({'segments': [{'start': 1, 'end': 3, 'text': 'hello'}]}))
    history = History({'task_id': 't', 'transcription_path': str(path), 'translations': {}})
    service = Documents(history, tmp_path)
    view = service.read('t', 'source', 'translation')
    view = service.save('t', 'source', 'translation', view['revision'], [dict(index=0, source_text='edited', start=1.1, end=2.9)])
    assert history.task['translations'] == {}
    assert view['rows'][0]['target_text'] == 'edited'
    assert view['rows'][0]['start'] == 1.1


def test_explicit_missing_burn_language_does_not_fall_back(tmp_path, monkeypatch):
    from app.services.video_burn_service import VideoBurnService
    service = VideoBurnService()
    loaded = []
    monkeypatch.setattr(service, '_load_transcription', lambda path: loaded.append(path))
    with pytest.raises(ValueError, match='subtitle data'):
        service._generate_ass({'task_id': 't', 'translations': {'en': 'english'}, 'translation_path': 'english'}, False, True, {}, tmp_path, target_lang='fr')
    assert loaded == []


def test_copy_edit_reset_and_conflict(tmp_path):
    path = tmp_path / "translated.json"
    path.write_text(json.dumps({"segments": [{"start": 0, "end": 2, "text": "first"}]}))
    service = Documents(History({"task_id": "task", "translations": {"en": str(path)}}), tmp_path)
    draft = service.from_translation("task", "en", "0")
    edited = service.save("task", "en", "dubbing", draft["revision"], [{"index": 0, "target_text": ""}])
    assert edited["rows"][0]["target_text"] == ""
    assert json.loads(path.read_text())["segments"][0]["text"] == "first"
    with pytest.raises(DocumentConflict):
        service.from_translation("task", "en", draft["revision"])
    reset = service.from_translation("task", "en", edited["revision"])
    assert reset["rows"][0]["target_text"] == "first"


def test_timing_preserves_audio_and_rejects_superseded_generation(tmp_path):
    path = tmp_path / "en.json"
    path.write_text(json.dumps({"segments": [{"start": 1, "end": 3, "text": "hello"}]}))
    service = Documents(History({"task_id": "task", "translations": {"en": str(path)}}), tmp_path)
    old = service.begin_generation("task", "en", {"voice": "A"})
    run = service.begin_generation("task", "en", {"voice": "B"})
    audio = tmp_path / "clip.wav"
    audio.write_bytes(b"fixture")
    with pytest.raises(DocumentConflict):
        service.publish_generation("task", "en", old, audio=audio)
    service.publish_generation("task", "en", run, audio=audio, rows=[dict(index=0, start=1, end=2)])
    view = service.read("task", "en", "dubbing")
    saved = service.save("task", "en", "dubbing", view["revision"], [dict(index=0, start=1, end=1.9)])
    assert saved["audio_status"] == "current"
    assert saved["rows"][0]["end"] == 1.9
    assert service.load(service.ensure("task", "en"))["segments"][0]["end"] == 3
    with pytest.raises(DocumentConflict):
        service.publish_generation("task", "en", run, audio=audio)
    edited = service.save("task", "en", "dubbing", saved["revision"], [dict(index=0, target_text="edit")])
    assert edited["audio_status"] == "stale"


def test_legacy_translation_edit_archives_without_creating_manuscript(tmp_path):
    path = tmp_path / "en.json"
    path.write_text(json.dumps({"segments": [{"start": 1, "end": 3, "text": "legacy"}]}))
    history = History({"task_id": "t", "translations": {"en": str(path)}, "dubbing_audio_path": "old"})
    service = Documents(history, tmp_path)
    view = service.read("t", "en", "translation")
    service.save("t", "en", "translation", view["revision"], [dict(index=0, target_text="new")])
    state = service.state(history.task, "en")
    assert service.load(state["legacy_candidate"])["segments"][0]["text"] == "legacy"
    assert service.read("t", "en", "dubbing")["revision"] == "0"
    assert service.read("t", "en", "dubbing")["audio_status"] == "unknown"


def test_api_document_context_and_revision(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api import dubbing_documents as api

    path = tmp_path / "de.json"
    path.write_text(json.dumps({"segments": [{"start": 0, "end": 1, "text": "ja"}]}))
    history = History({"task_id": "t", "translations": {"de": str(path)}})
    monkeypatch.setattr(api, "history_manager", history)
    monkeypatch.setattr(api.settings, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(api, "_ensure_tasks_idle", lambda *args, **kwargs: None)
    app = FastAPI()
    app.include_router(api.router, prefix="/api")
    client = TestClient(app)
    url = "/api/tasks/t/documents/de/dubbing"
    assert client.get(url).json()["rows"] == []
    draft = client.post(url + "/from-translation", json={"expected_revision": "0"}).json()
    for edit in [dict(index=0, source_text="invalid"), dict(index=1, target_text="x"),
                 dict(index=0, start=2, end=1)]:
        response = client.put(url, json={"expected_revision": draft["revision"], "rows": [edit]})
        assert response.status_code == 400
    assert client.get(url).json() == draft
    service = Documents(history, tmp_path)
    run = service.begin_generation("t", "de", {})
    audio = tmp_path / "spoken words.wav"
    video = tmp_path / "clip.mp4"
    audio.write_bytes(b"a")
    video.write_bytes(b"v")
    service.publish_generation("t", "de", run, audio=audio, video=video)
    result = client.get(url).json()
    assert result["audio_path"] == "/static/output/spoken%20words.wav"
    assert result["video_path"] == "/static/output/clip.mp4"
    assert client.put(url, json={"expected_revision": "stale", "rows": []}).status_code == 409


def test_explicit_source_manuscript_uses_transcription(tmp_path):
    path = tmp_path / "source.json"
    path.write_text(json.dumps({"language": "en", "segments": [{"start": 0, "end": 1, "text": "hi"}]}))
    service = Documents(History({"task_id": "task", "transcription_path": str(path)}), tmp_path)
    with pytest.raises(ValueError):
        service.ensure("task", "ja")
    manuscript = service.load(service.ensure("task", "source"))
    assert manuscript == json.loads(path.read_text())


def test_unchanged_times_and_text_are_noop(tmp_path):
    path = tmp_path / "en.json"
    path.write_text(json.dumps({"segments": [{"start": 1, "end": 3, "text": "first"}]}))
    service = Documents(History({"task_id": "t", "translations": {"en": str(path)}}), tmp_path)
    view = service.from_translation("t", "en", "0")
    assert service.save("t", "en", "dubbing", view["revision"], view["rows"]) == view
    view["rows"][0]["target_text"] = "updated"
    assert service.save("t", "en", "dubbing", view["revision"], view["rows"])["rows"] == view["rows"]


def test_idle_check_uses_committed_snapshot(tmp_path, monkeypatch):
    from fastapi import HTTPException
    from app.api import dubbing_documents as api
    path = tmp_path / "en.json"
    path.write_text(json.dumps({"segments": [{"start": 1, "end": 3, "text": "first"}]}))
    history = History({"task_id": "t", "translations": {"en": str(path)}})
    monkeypatch.setattr(api, "history_manager", history)
    monkeypatch.setattr(api.settings, "OUTPUT_DIR", tmp_path)
    def race(tasks, **kwargs):
        history.task.update(state_revision=1, dubbing_status="processing")
    monkeypatch.setattr(api, "_ensure_tasks_idle", race)
    with pytest.raises(HTTPException) as raised:
        api.from_translation("t", "en", api.Revision(expected_revision="0"))
    assert raised.value.status_code == 409
    assert "dubbing_documents" not in history.task
    assert list(tmp_path.rglob("*.json")) == [path]


def test_translation_source_rejects_target_edit(tmp_path):
    path = tmp_path / "source.json"
    path.write_text(json.dumps({"segments": [{"start": 1, "end": 3, "text": "first"}]}))
    history = History({"task_id": "t", "transcription_path": str(path)})
    service = Documents(history, tmp_path)
    view = service.read("t", "source", "translation")
    with pytest.raises(ValueError, match="target text"):
        service.save("t", "source", "translation", view["revision"], [dict(index=0, target_text="lost")])
    assert "translations" not in history.task


def test_busy_document_rejection_has_distinct_code(tmp_path,monkeypatch):
    from fastapi import HTTPException
    from app.api import dubbing_documents as api
    path=tmp_path/'source.json';path.write_text(json.dumps({'segments':[{'start':0,'end':1,'text':'hello'}]}))
    h=History({'task_id':'t','transcription_path':str(path)})
    monkeypatch.setattr(api,'history_manager',h);monkeypatch.setattr(api.settings,'OUTPUT_DIR',tmp_path)
    def busy(*a,**k):raise HTTPException(409,'Task is running')
    monkeypatch.setattr(api,'_ensure_tasks_idle',busy)
    with pytest.raises(HTTPException) as exc:api.save('t','source','translation',api.Save(expected_revision='old',rows=[]))
    assert exc.value.headers['X-Document-Error-Code']=='busy'


def test_busy_http_code_and_revision_code_are_distinct(tmp_path,monkeypatch):
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    from app.api import dubbing_documents as api
    path=tmp_path/'source.json';path.write_text(json.dumps({'segments':[{'start':0,'end':1,'text':'hello'}]}))
    h=History({'task_id':'t','transcription_path':str(path)})
    monkeypatch.setattr(api,'history_manager',h);monkeypatch.setattr(api.settings,'OUTPUT_DIR',tmp_path)
    app=FastAPI();app.include_router(api.router,prefix='/api');client=TestClient(app)
    def idle(tasks,**kwargs):
        if h.task.get('pipeline_status')=='processing':raise HTTPException(409,'Task running')
    monkeypatch.setattr(api,'_ensure_tasks_idle',idle)
    url='/api/tasks/t/documents/source/translation'
    h.task['pipeline_status']='processing'
    for response in [client.put(url,json={'expected_revision':'old','rows':[]}),client.post('/api/tasks/t/documents/source/dubbing/from-source',json={'expected_revision':'0'})]:
        assert response.status_code==409
        assert response.headers['X-Document-Error-Code']=='busy'
        assert isinstance(response.json()['detail'],str)
    h.task['pipeline_status']=None
    response=client.put(url,json={'expected_revision':'old','rows':[]})
    assert response.headers['X-Document-Error-Code']=='revision_conflict'


def test_worker_start_after_idle_check_is_retryable_busy(tmp_path,monkeypatch):
    from fastapi import HTTPException
    from app.api import dubbing_documents as api
    path=tmp_path/'source.json';path.write_text(json.dumps({'segments':[{'start':0,'end':1,'text':'hello'}]}))
    h=History({'task_id':'t','transcription_path':str(path)})
    monkeypatch.setattr(api,'history_manager',h);monkeypatch.setattr(api.settings,'OUTPUT_DIR',tmp_path)
    def idle(tasks,**kwargs):
        if h.task.get('pipeline_status')=='processing':raise HTTPException(409,'Task running')
        h.task.update(state_revision=1,pipeline_status='processing')
    monkeypatch.setattr(api,'_ensure_tasks_idle',idle)
    revision=Documents(h,tmp_path).read('t','source','translation')['revision']
    with pytest.raises(HTTPException) as exc:api.save('t','source','translation',api.Save(expected_revision=revision,rows=[api.Edit(index=0,source_text='changed')]))
    assert exc.value.headers['X-Document-Error-Code']=='busy'
    assert json.loads(path.read_text())['segments'][0]['text']=='hello'


def test_character_review_is_local_to_each_document_and_blocks_synthesis(tmp_path):
    path = tmp_path / 'zh.json'
    path.write_text(json.dumps({'segments': [dict(start=0, end=2, text='场景就 ожи活了')]}))
    history = History(dict(task_id='t', target_lang='Chinese', translations={'Chinese': str(path)}))
    docs = Documents(history, tmp_path)
    docs.ensure('t', 'Chinese')
    draft = docs.read('t', 'Chinese', 'dubbing')
    assert draft['rows'][0]['character_review']
    with pytest.raises(ValueError, match='rows: 1'):
        docs.begin_generation('t', 'Chinese', {})
    docs.save('t', 'Chinese', 'dubbing', draft['revision'], [dict(index=0, confirm_characters=True)])
    assert docs.read('t', 'Chinese', 'translation')['rows'][0]['character_review']
    assert docs.begin_generation('t', 'Chinese', {})['token']
    draft = docs.read('t', 'Chinese', 'dubbing')
    docs.save('t', 'Chinese', 'dubbing', draft['revision'], [dict(index=0, target_text='场景ж活了')])
    with pytest.raises(ValueError, match='rows: 1'):
        docs.begin_generation('t', 'Chinese', {})


@pytest.mark.parametrize("context", ["translation", "dubbing"])
def test_proof_import_preview_apply_restore_and_isolation(tmp_path, monkeypatch, context):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api import dubbing_documents as api

    paths = {}
    for lang, text in [('source', 'Game'), ('zh', '游戏')]:
        path = tmp_path / (lang + '.json')
        path.write_text(json.dumps({'segments': [dict(start=0, end=2, text=text)]}))
        paths[lang] = str(path)
    history = History(dict(task_id='t', target_lang='zh', translations={'zh': paths['zh']},
                           transcription_path=paths['source']))
    Documents(history, tmp_path).ensure('t', 'zh')
    monkeypatch.setattr(api, 'history_manager', history)
    monkeypatch.setattr(api.settings, 'OUTPUT_DIR', tmp_path)
    monkeypatch.setattr(api, '_ensure_tasks_idle', lambda *args, **kwargs: None)
    app = FastAPI()
    app.include_router(api.router, prefix='/api')
    client = TestClient(app)
    base = '/api/tasks/t/documents/zh/'
    other = base + ('translation' if context == 'dubbing' else 'dubbing')
    url = base + context
    untouched = client.get(other).json()['rows']
    view = client.get(url).json()
    rev = view['revision']
    proof = url + '/proof/json?revision=' + rev
    original = copy.deepcopy(history.task)
    doc = client.get(proof).json()
    assert doc['rows'][0]['source'] == 'Game'
    doc['rows'][0]['revision'] = '新译文'
    upload = dict(file=('test.json', json.dumps(doc)))
    assert client.post(other + '/proof/json?revision=' + client.get(other).json()['revision'],
                       files=upload).status_code == 400
    diff = client.post(proof, files=upload).json()
    assert diff == dict(revision=rev, rows=[dict(index=0, target_text='新译文')])
    assert history.task == original
    body = dict(expected_revision=rev, rows=diff['rows'])
    saved = client.put(url, json=body).json()
    assert saved['rows'][0]['target_text'] == '新译文'
    assert client.post(proof, files=upload).status_code == 409
    assert client.put(url, json=body).status_code == 409
    assert client.get(other).json()['rows'] == untouched
    restore = dict(expected_revision=saved['revision'], rows=[dict(index=0, target_text='游戏')])
    assert client.put(url, json=restore).json()['rows'] == view['rows']
    assert client.get(other).json()['rows'] == untouched
