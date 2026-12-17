import json, asyncio, functools
from unittest.mock import AsyncMock
import pytest
from test_independent_documents import History
from app.services.dubbing_documents import Documents, DocumentConflict
from app.services.dubbing_manuscript import generate_from_source, source_utterances

def run_async(fn):
    @functools.wraps(fn)
    def wrapped(*args, **kwargs): return asyncio.run(fn(*args, **kwargs))
    return wrapped

def fixture(tmp_path):
    source={'video_source':'fixture.mp4','language':'en','segments':[{'start':0,'end':2,'text':'This is','confidence':1},{'start':2.1,'end':4,'text':'a complete sentence.','confidence':1},{'start':4.2,'end':6,'text':'Another sentence.','confidence':1}]}
    path=tmp_path/'source.json';path.write_text(json.dumps(source))
    translated=tmp_path/'translated.json';translated.write_text(json.dumps({**source,'segments':[{**r,'text':'翻译--manual'} for r in source['segments']]}))
    h=History({'task_id':'t','transcription_path':str(path),'translations':{'Chinese':str(translated)}})
    return Documents(h,tmp_path),source,translated

@run_async
async def test_source_translation_groups_not_manual_subtitle_copy(tmp_path):
    d,source,path=fixture(tmp_path);before=path.read_bytes()
    async def translate(result,lang,**kwargs):
        assert len(result.segments)==2
        assert result.segments[0].text=='This is a complete sentence.'
        assert kwargs['fit_to_duration'] is True
        return result.model_copy(update={'segments':[r.model_copy(update={'text':'口播'+str(i)}) for i,r in enumerate(result.segments)]})
    translator=AsyncMock();translator.translate_full_result.side_effect=translate
    view=await generate_from_source(d,'t','Chinese','0',translator=translator)
    assert view['rows'][0]['source_indices']==[0,1]
    assert view['rows'][0]['source_text']=='This is a complete sentence.'
    assert view['rows'][0]['target_text']=='口播0'
    assert path.read_bytes()==before
    revision=view['revision']
    await generate_from_source(d,'t','Chinese',revision,translator=translator)
    assert len(d.state(d.task('t'),'Chinese')['versions'])==1

@run_async
async def test_source_edit_during_translation_cannot_publish(tmp_path):
    d,source,path=fixture(tmp_path)
    async def translate(result,*args,**kwargs):
        d.history.task['state_revision']=d.history.task.get('state_revision',0)+1
        return result
    translator=AsyncMock();translator.translate_full_result.side_effect=translate
    with pytest.raises(DocumentConflict):await generate_from_source(d,'t','Chinese','0',translator=translator)
    assert not d.state(d.task('t'),'Chinese')

@run_async
async def test_same_language_grouping_needs_no_model(tmp_path):
    d,source,path=fixture(tmp_path);translator=AsyncMock()
    view=await generate_from_source(d,'t','source','0',translator=translator)
    assert len(view['rows'])==2
    translator.translate_full_result.assert_not_called()

@run_async
async def test_explicit_regeneration_clears_obsolete_compression(tmp_path):
    d,source,path=fixture(tmp_path)
    view=await generate_from_source(d,'t','source','0')
    d.history.task.update(pipeline_status='awaiting_compression', compression_request={'segment_indices':[99]}, dubbing_review={'old':True})
    await generate_from_source(d,'t','source',view['revision'])
    assert d.history.task['compression_request'] is None
    assert d.history.task['dubbing_review'] is None
    assert d.history.task['pipeline_status']=='awaiting_dubbing_edit'


@run_async
async def test_manuscript_ready_is_emitted_only_after_committed_publication(tmp_path, monkeypatch):
    d,source,path=fixture(tmp_path)
    events=[]
    def receive(key, event):
        assert d.state(d.task(key),'source').get('path')
        assert event['state_revision']==d.task(key)['state_revision']
        assert not any(name in event for name in ('path','dubbing_documents'))
        events.append(event)
    monkeypatch.setattr('app.core.events._emit_event',receive)
    await generate_from_source(d,'t','source','0')
    assert len(events)==1 and events[0]['dubbing_manuscript_ready'] is True
    from app.core.events import task_event_snapshot
    snapshot = task_event_snapshot(d.task('t'))
    assert snapshot['dubbing_manuscript_revisions']=={'source':d.state(d.task('t'),'source')['revision']}
    assert 'dubbing_documents' not in snapshot


@run_async
async def test_source_generation_exposes_owned_translate_progress_before_ready(tmp_path, monkeypatch):
    d,_,_=fixture(tmp_path)
    d.history.task.update(status='pipeline_dubbing',pipeline_status='processing',pipeline_stage='pipeline_dubbing')
    events=[]
    monkeypatch.setattr('app.core.events._emit_event',lambda key,event:events.append(event))
    async def translate(result,*args,**kwargs):
        assert d.task('t')['status']=='translating'
        assert d.task('t')['pipeline_stage']=='pipeline_translating'
        assert events[-1]['progress_percent']==0
        await kwargs['progress_callback'](1,2)
        assert d.task('t')['progress_percent']==50
        assert events[-1]['progress_percent']==50
        assert not d.state(d.task('t'),'Chinese').get('path')
        return result
    translator=AsyncMock();translator.translate_full_result.side_effect=translate
    await generate_from_source(d,'t','Chinese','0',translator=translator)
    ready=next(e for e in events if e.get('dubbing_manuscript_ready'))
    assert ready['progress_percent']==100 and ready['status']=='translating'
    assert d.task('t')['pipeline_stage']=='pipeline_dubbing'
    assert [e['state_revision'] for e in events]==sorted(set(e['state_revision'] for e in events))

@run_async
async def test_translate_progress_real_run_has_no_extra_revision_and_rejects_edit(tmp_path, monkeypatch):
    from app.core.history import HistoryManager
    from app.core.task_run import TaskRun, task_run_scope
    from app.core.events import task_event_snapshot
    d,_,_=fixture(tmp_path)
    h=HistoryManager(tmp_path/'history.json')
    key=h.create_task('v.mp4','upload',target_lang='Chinese')
    h.update_task(key,{**d.task('t'),'task_id':key,'status':'pipeline_dubbing','pipeline_status':'processing','pipeline_stage':'pipeline_dubbing','pipeline_run_id':'run'})
    d=Documents(h,tmp_path)
    events=[]
    monkeypatch.setattr('app.core.events._emit_event',lambda key,e:events.append(e))
    async def translate(result,*args,**kwargs):
        first=h.get_task(key)
        assert events[-1]['state_revision']==first['state_revision']
        assert task_event_snapshot(first)['status']=='translating'
        await kwargs['progress_callback'](1,2)
        assert h.get_task(key)['state_revision']==first['state_revision']+1
        h.update_task(key,{'message':'user edit','transcription_path':first['transcription_path']})
        return result
    translator=AsyncMock();translator.translate_full_result.side_effect=translate
    with task_run_scope(TaskRun(key,'run')):
        with pytest.raises(DocumentConflict):await generate_from_source(d,key,'Chinese','0',translator=translator)
    assert h.get_task(key)['message']=='user edit'
    assert not d.state(h.get_task(key),'Chinese')

@run_async
async def test_translate_failure_is_attributed_to_translate_and_idle_success_restores(tmp_path,monkeypatch):
    d,_,_=fixture(tmp_path);d.history.task.update(status='transcribed',pipeline_stage=None)
    monkeypatch.setattr('app.core.events._emit_event',lambda *a:None)
    translator=AsyncMock();translator.translate_full_result.side_effect=RuntimeError('model failed')
    with pytest.raises(RuntimeError):await generate_from_source(d,'t','Chinese','0',translator=translator)
    assert d.task('t')['failed_stage']=='pipeline_translating'
    assert d.task('t')['status']=='failed'
    d.history.task.update(status='transcribed',pipeline_stage=None)
    async def succeed(result,*a,**k):return result
    translator.translate_full_result.side_effect=succeed
    await generate_from_source(d,'t','Chinese','0',translator=translator)
    assert d.task('t')['status']=='transcribed'
    assert d.task('t')['pipeline_stage'] is None

@run_async
async def test_cancelled_real_run_cannot_start_translation(tmp_path,monkeypatch):
    from app.core.history import HistoryManager
    from app.core.task_run import TaskRun, task_run_scope
    d,_,_=fixture(tmp_path);h=HistoryManager(tmp_path/'cancel-history.json')
    key=h.create_task('v.mp4','upload',target_lang='Chinese')
    h.update_task(key,{**d.task('t'),'task_id':key,'pipeline_run_id':'run'})
    d=Documents(h,tmp_path);before=h.get_task(key);translator=AsyncMock()
    with task_run_scope(TaskRun(key,'run',active=False)):
        with pytest.raises(DocumentConflict):await generate_from_source(d,key,'Chinese','0',translator=translator)
    assert h.get_task(key)==before
    translator.translate_full_result.assert_not_called()


def test_production_first_dub_translates_before_synthesis_and_rerun_skips(tmp_path,monkeypatch):
    from app.services import dubbing_service as api
    from app.services.translation_service import translation_service
    d,_,_=fixture(tmp_path);h=d.history
    video=tmp_path/'video.mp4';video.write_bytes(b'v')
    h.task.update(filename='v.mp4',upload_path=str(video),status='pipeline_dubbing',pipeline_status='processing',pipeline_stage='pipeline_dubbing')
    monkeypatch.setattr(api,'history_manager',h)
    monkeypatch.setattr(api.settings,'OUTPUT_DIR',tmp_path)
    monkeypatch.setattr(api.settings,'TEMP_DIR',tmp_path/'temp')
    monkeypatch.setattr(api.settings,'TTS_MODE','edge')
    trace=[]
    monkeypatch.setattr('app.core.events._emit_event',lambda key,event:trace.append((event.get('status'),event.get('progress_percent'),event.get('dubbing_manuscript_ready',False))))
    monkeypatch.setattr(api,'emit_event',lambda *a:None)
    async def translate(result,*a,**kw):
        assert h.task['pipeline_stage']=='pipeline_translating'
        assert trace[-1]==('translating',0,False)
        await kw['progress_callback'](1,2)
        assert trace[-1]==('translating',50,False)
        return result
    monkeypatch.setattr(translation_service,'translate_full_result',translate)
    service=api.DubbingService();monkeypatch.setattr(service,'_verify_ffmpeg',lambda:None);monkeypatch.setattr(service,'_probe_duration',lambda p:6)
    async def synth(*a,**kw):
        assert h.task['pipeline_stage']=='pipeline_dubbing'
        assert d.state(h.task,'Chinese').get('path')
        trace.append(('synthesis',0,False))
        raise RuntimeError('test synthesis boundary')
    monkeypatch.setattr(service,'_synthesize_all',synth)
    with pytest.raises(RuntimeError,match='test synthesis boundary'):service.dub('t','Chinese','voice',1.)
    assert trace.index(('translating',100,True))<trace.index(('synthesis',0,False))
    trace.clear();h.task.update(status='pipeline_dubbing',pipeline_stage='pipeline_dubbing')
    with pytest.raises(RuntimeError,match='test synthesis boundary'):service.dub('t','Chinese','voice',1.)
    assert trace==[('synthesis',0,False)]
