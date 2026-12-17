from pathlib import Path
import json
import pytest
from test_independent_documents import History
from app.services.dubbing_documents import Documents, DocumentConflict

def test_bound_result_and_cancel(tmp_path):
    p=tmp_path/'t.json'; p.write_text(json.dumps({'segments':[{'start':0,'end':2,'text':'hello'}]}))
    d=Documents(History({'task_id':'t','translations':{'en':str(p)}}),tmp_path)
    run=d.begin_generation('t','en',{})
    with pytest.raises(DocumentConflict): d.result('t','en','dubbing',require_current=True)
    audio=tmp_path/'a.wav'; audio.write_bytes(b'a')
    d.publish_generation('t','en',run,audio=audio,rows=[dict(index=0,start=.2,end=1.8,precision='actual')])
    assert d.result('t','en','dubbing',require_current=True)['segments'][0]['start']==.2
    assert d.read('t','en','dubbing')['rows'][0]['precision']=='actual'
    d.invalidate_generation('t','en',run)
    with pytest.raises(DocumentConflict): d.generation_current('t','en',run)


def test_export_accepts_explicit_document_context():
    import inspect
    from app.api.translation import export_subtitles
    assert "document_context" in inspect.signature(export_subtitles).parameters
    assert "target_lang" in inspect.signature(export_subtitles).parameters


def test_render_preserves_manual_timing(tmp_path):
    p=tmp_path/'t.json'; p.write_text(json.dumps({'segments':[{'start':0,'end':2,'text':'hello'}]}))
    d=Documents(History({'task_id':'t','translations':{'en':str(p)}}),tmp_path)
    run=d.begin_generation('t','en',{})
    audio=tmp_path/'a.wav'; audio.write_bytes(b'a')
    d.publish_generation('t','en',run,audio=audio,rows=[dict(index=0,start=.2,end=1.8)])
    v=d.read('t','en','dubbing')
    d.save('t','en','dubbing',v['revision'],[dict(index=0,start=.3,end=1.7)])
    state=d.state(d.task('t'),'en')
    video=tmp_path/'v.mp4'; video.write_bytes(b'v')
    d.publish_render('t','en',state['revision'],state['audio_id'],video)
    assert d.read('t','en','dubbing')['rows'][0]['start']==.3


def test_dubbed_export_uses_overlay_and_rejects_stale_audio(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api import translation as api
    source = dict(video_source="video", language="en", segments=[dict(start=0,end=2,text="original",confidence=1)])
    p=tmp_path/"en.json"; p.write_text(json.dumps(source))
    history=History(dict(task_id="t",target_lang="en",translations={"en":str(p)},translation_path=str(p)))
    history.update_task=lambda key, fields: history.task.update(fields) or history.get_task(key)
    d=Documents(history,tmp_path)
    view=d.from_translation("t","en","0")
    d.save("t","en","dubbing",view["revision"],[dict(index=0,target_text="spoken")])
    run=d.begin_generation("t","en",{})
    audio=tmp_path/"audio.wav"; audio.write_bytes(b"wave")
    d.publish_generation("t","en",run,audio=audio,rows=[dict(index=0,start=.3,end=1.7,precision="actual")])
    monkeypatch.setattr(api,"history_manager",history)
    monkeypatch.setattr(api.settings,"OUTPUT_DIR",tmp_path)
    monkeypatch.setattr(api.pipeline_service,"is_busy",lambda key:False)
    monkeypatch.setattr(api,"translation_busy",lambda key:False)
    monkeypatch.setattr(api.subtitle_formatter,"save_to_file",lambda content,name,ext: (tmp_path/(name+"."+ext)).write_text(content) and tmp_path/(name+"."+ext))
    app=FastAPI();app.include_router(api.router)
    client=TestClient(app)
    response=client.post("/export",data=dict(json_path=str(p),task_id="t",target_lang="en",document_context="dubbing",download="false"))
    assert response.status_code==200,response.text
    state=d.state(d.task("t"),"en")
    exported=Path(state["subtitle_outputs"]["srt"]).read_text()
    assert "spoken" in exported and "00:00:00,300" in exported
    assert "original" not in exported
    assert state["exports_revision"]==state["revision"]
    view=d.read("t","en","dubbing")
    d.save("t","en","dubbing",view["revision"],[dict(index=0,target_text="new speech")])
    response=client.post("/export",data=dict(json_path=str(p),task_id="t",target_lang="en",document_context="dubbing",download="false"))
    assert response.status_code==409


def test_burn_reads_dubbed_script_and_actual_overlay(tmp_path,monkeypatch):
    from app.services import video_burn_service as api
    p=tmp_path/"en.json";p.write_text(json.dumps(dict(video_source="video",language="en",segments=[dict(start=0,end=2,text="spoken",confidence=1)])))
    h=History(dict(task_id="t",translations={"en":str(p)}));d=Documents(h,tmp_path)
    run=d.begin_generation("t","en",{})
    a=tmp_path/"a.wav";a.write_bytes(b"a")
    d.publish_generation("t","en",run,audio=a,rows=[dict(index=0,start=.4,end=1.6)])
    monkeypatch.setattr(api,"history_manager",h);monkeypatch.setattr(api.settings,"OUTPUT_DIR",tmp_path)
    service=api.VideoBurnService()
    path,_=service._generate_ass(h.get_task("t"),False,True,{},tmp_path,"en",dubbed=True)
    content=path.read_text(encoding="utf-8-sig")
    assert "spoken" in content and "0:00:00.40" in content


def test_delete_owns_all_immutable_snapshots_and_media_runs(tmp_path,monkeypatch):
    from app.api import tasks as api
    p=tmp_path/"en.json";p.write_text(json.dumps({"segments":[dict(start=0,end=2,text="hello")]}))
    d=Documents(History(dict(task_id="t",translations={"en":str(p)})),tmp_path)
    for i in range(2):
        run=d.begin_generation("t","en",{})
        audio=tmp_path/(str(i)+".wav");audio.write_bytes(b"a")
        d.publish_generation("t","en",run,audio=audio)
    task=d.task("t")
    untouched=tmp_path/"untouched.json";untouched.write_text("keep")
    monkeypatch.setattr(api.settings,"OUTPUT_DIR",tmp_path)
    monkeypatch.setattr(api,"_is_safe_path",lambda path: path.resolve().is_relative_to(tmp_path))
    api._delete_subtitle_versions(task)
    assert not list((tmp_path/"documents").glob("*/*.json"))
    assert not (tmp_path/"0.wav").exists() and not (tmp_path/"1.wav").exists()
    assert untouched.read_text()=="keep"


def test_terminal_generation_cas_rejects_interleaved_new_run(tmp_path):
    p=tmp_path/"s.json";p.write_text(json.dumps({"segments":[dict(start=0,end=2,text="hello")]}))
    h=History(dict(task_id="t",translations={"en":str(p)}));d=Documents(h,tmp_path)
    old=d.begin_generation("t","en",{})
    original=h.compare_and_update_task
    def interleave(key,revision,fields):
        h.compare_and_update_task=original
        d.begin_generation("t","en",{"voice":"new"})
        h.task["dubbing_status"]="processing"
        return original(key,revision,fields)
    h.compare_and_update_task=interleave
    with pytest.raises(DocumentConflict):
        d.generation_status("t","en",old,{"dubbing_status":"failed"},invalidate=True)
    assert h.task["dubbing_status"]=="processing"


def test_cross_language_generation_retires_global_owner(tmp_path):
    p=tmp_path/"s.json";p.write_text(json.dumps({"segments":[dict(start=0,end=2,text="hello")]}))
    h=History(dict(task_id="t",translations={"en":str(p),"ja":str(p)}));d=Documents(h,tmp_path)
    old=d.begin_generation("t","en",{})
    newer=d.begin_generation("t","ja",{})
    with pytest.raises(DocumentConflict): d.generation_status("t","en",old,{"dubbing_status":"failed"})
    assert h.task["dubbing_generation_token"]==newer["token"]


def test_old_direct_validation_error_does_not_overwrite_new_run(tmp_path,monkeypatch):
    from app.api import dubbing as api
    p=tmp_path/"s.json";p.write_text(json.dumps({"segments":[dict(start=0,end=2,text="hello")]}))
    h=History(dict(task_id="t",translations={"en":str(p),"ja":str(p)}));d=Documents(h,tmp_path)
    monkeypatch.setattr(api,"history_manager",h)
    def late_error(*args):
        d.begin_generation("t","ja",{})
        h.task["dubbing_status"]="processing"
        raise ValueError("old validation failure")
    monkeypatch.setattr(api.dubbing_service,"dub",late_error)
    api._run_dubbing_task("t","en","voice",1,None)
    assert h.task["dubbing_status"]=="processing"


def test_old_failing_burn_cannot_overwrite_new_generation(tmp_path,monkeypatch):
    import io
    from app.services import video_burn_service as api
    p=tmp_path/"s.json";p.write_text(json.dumps(dict(video_source="v",language="en",segments=[dict(start=0,end=2,text="hello",confidence=1)])))
    video=tmp_path/"v.mp4";video.write_bytes(b"v")
    h=History(dict(task_id="t",filename="v.mp4",upload_path=str(video),translations={"en":str(p),"ja":str(p)}));d=Documents(h,tmp_path)
    run=d.begin_generation("t","en",{})
    audio=tmp_path/"a.wav";audio.write_bytes(b"a")
    d.publish_generation("t","en",run,audio=audio,video=video)
    monkeypatch.setattr(api,"history_manager",h);monkeypatch.setattr(api.settings,"OUTPUT_DIR",tmp_path);monkeypatch.setattr(api.settings,"TEMP_DIR",tmp_path/"temp")
    monkeypatch.setattr(api,"emit_event",lambda *args:None)
    monkeypatch.setattr(api,"select_encoder",lambda *args:dict(codec="h264",encoder="libx264",bitrate=100000,software=True))
    service=api.VideoBurnService()
    monkeypatch.setattr(service,"_probe_video_profile",lambda *args:dict(width=320,height=180,duration=2,probed=False))
    class FailedProcess:
        returncode=1
        stderr=io.BytesIO(b"old render failed")
        def wait(self):
            d.begin_generation("t","ja",{})
            h.task.update(dubbing_status="processing",burn_status="new-owner")
    monkeypatch.setattr(api.subprocess,"Popen",lambda *args,**kwargs:FailedProcess())
    with pytest.raises(DocumentConflict):
        service.burn("t",False,True,{},"en",str(video),"dubbing_video_path")
    assert h.task["dubbing_status"]=="processing" and h.task["burn_status"]=="new-owner"


def test_old_worker_cleanup_preserves_new_events_and_own_cancellation():
    import threading
    from app.services.dubbing_service import DubbingService, DubbingCancelled
    service=DubbingService()
    old_cancel,old_done,new_cancel,new_done=[threading.Event() for _ in range(4)]
    service._cancel_events["t"]=new_cancel;service._finished_events["t"]=new_done
    service._worker_context=threading.local();service._worker_context.task_id="t";service._worker_context.cancel_event=old_cancel
    old_cancel.set()
    with pytest.raises(DubbingCancelled): service._check_cancelled("t")
    service._finish_worker("t",old_cancel,old_done)
    assert old_done.is_set() and not new_done.is_set()
    assert service._cancel_events["t"] is new_cancel and service._finished_events["t"] is new_done


def test_generation_loads_captured_script_after_interleaved_edit_and_fails_safely(tmp_path,monkeypatch):
    from app.services import dubbing_service as api
    p=tmp_path/"s.json";p.write_text(json.dumps(dict(video_source="v",language="en",segments=[dict(start=0,end=2,text="old speech",confidence=1)])))
    video=tmp_path/"v.mp4";video.write_bytes(b"v")
    h=History(dict(task_id="t",filename="v.mp4",upload_path=str(video),translations={"en":str(p)}));d=Documents(h,tmp_path)
    d.ensure("t","en")
    original=Documents.begin_generation
    def edit_before_claim(self,key,lang,options):
        view=self.read(key,lang,"dubbing")
        self.save(key,lang,"dubbing",view["revision"],[dict(index=0,target_text="new speech")])
        return original(self,key,lang,options)
    monkeypatch.setattr(Documents,"begin_generation",edit_before_claim)
    monkeypatch.setattr(api,"history_manager",h);monkeypatch.setattr(api.settings,"OUTPUT_DIR",tmp_path);monkeypatch.setattr(api.settings,"TEMP_DIR",tmp_path/"temp");monkeypatch.setattr(api.settings,"TTS_MODE","edge")
    monkeypatch.setattr(api,"emit_event",lambda *args:None)
    service=api.DubbingService();monkeypatch.setattr(service,"_verify_ffmpeg",lambda:None);monkeypatch.setattr(service,"_probe_duration",lambda p:2)
    captured=[]
    async def stop(groups,*args):
        captured.extend(row.text for row in groups)
        raise RuntimeError("provider failed after claim")
    monkeypatch.setattr(service,"_synthesize_all",stop)
    with pytest.raises(RuntimeError):service.dub("t","en","voice",1)
    assert captured==["new speech"] and h.task["dubbing_status"]=="failed"
    assert not service._cancel_events and not service._finished_events
    assert json.loads(p.read_text())["segments"][0]["text"]=="old speech"


def test_render_rejects_old_input_when_new_generation_wins_before_claim(tmp_path,monkeypatch):
    from app.services import video_burn_service as api
    p=tmp_path/"s.json";p.write_text(json.dumps(dict(video_source="v",language="en",segments=[dict(start=0,end=2,text="hello",confidence=1)])))
    old_video=tmp_path/"old.mp4";old_video.write_bytes(b"old")
    new_video=tmp_path/"new.mp4";new_video.write_bytes(b"new")
    audio=tmp_path/"a.wav";audio.write_bytes(b"a")
    h=History(dict(task_id="t",filename="v.mp4",upload_path=str(old_video),translations={"en":str(p)}));d=Documents(h,tmp_path)
    run=d.begin_generation("t","en",{});d.publish_generation("t","en",run,audio=audio,video=old_video)
    original=Documents.begin_render
    def replace_before_render(self,key,lang):
        run=self.begin_generation(key,lang,{"voice":"new"})
        self.publish_generation(key,lang,run,audio=audio,video=new_video)
        return original(self,key,lang)
    monkeypatch.setattr(Documents,"begin_render",replace_before_render)
    monkeypatch.setattr(api,"history_manager",h);monkeypatch.setattr(api.settings,"OUTPUT_DIR",tmp_path)
    with pytest.raises(DocumentConflict):api.VideoBurnService().burn("t",False,True,{},"en",str(old_video),"dubbing_video_path")
    assert d.state(d.task("t"),"en")["video_path"]==str(new_video)
