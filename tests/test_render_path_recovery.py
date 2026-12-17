import asyncio
import io
import json
from pathlib import Path

import pytest
from test_independent_documents import History
from app.services.dubbing_documents import Documents


def fixture(tmp_path):
    source = tmp_path/'source.json'
    source.write_text(json.dumps(dict(video_source='v', language='en', segments=[dict(start=0,end=2,text='hello',confidence=1)])))
    audio=tmp_path/'voice.wav';audio.write_bytes(b'a')
    video=tmp_path/'raw.mp4';video.write_bytes(b'v')
    h=History(dict(task_id='t', filename='Chinese 中文 50% # test.mp4', transcription_path=str(source), target_lang='en', translations={'en':str(source)}, dubbing_voice='voice', dubbing_speed=1., dubbing_target_lang='en', dubbing_status='completed', dubbing_audio_path=str(audio), dubbing_raw_video_path=str(video), dubbing_video_path=str(video)))
    h.update_task=lambda key,fields:h.task.update(fields) or h.get_task(key)
    d=Documents(h,tmp_path);run=d.begin_generation('t','en',{})
    d.publish_generation('t','en',run,audio=audio,video=video)
    return h,d,video


def test_successful_burn_registers_encoded_filename(tmp_path,monkeypatch):
    from app.services import video_burn_service as api
    h,d,video=fixture(tmp_path)
    monkeypatch.setattr(api,'history_manager',h);monkeypatch.setattr(api.settings,'OUTPUT_DIR',tmp_path);monkeypatch.setattr(api.settings,'TEMP_DIR',tmp_path/'temp')
    monkeypatch.setattr(api,'emit_event',lambda *args:None)
    monkeypatch.setattr(api,'select_encoder',lambda *a,**k:dict(codec='h264',encoder='libx264',bitrate=100000,software=True))
    service=api.VideoBurnService()
    monkeypatch.setattr(service,'_probe_video_profile',lambda *a:dict(width=320,height=180,duration=2,probed=False))
    monkeypatch.setattr(service,'_generate_ass',lambda *a:(tmp_path/'caption.ass',2))
    class Process:
        returncode=0
        stderr=io.BytesIO(b'')
        def __init__(self,cmd,**kwargs):Path(cmd[-1]).write_bytes(b'rendered')
        def wait(self):return 0
    monkeypatch.setattr(api.subprocess,'Popen',Process)
    url=service.burn('t',False,True,{},'en',str(video),'dubbing_video_path')
    assert '%20' in url and '%25' in url and '%23' in url
    assert Path(d.state(h.task,'en')['video_path']).read_bytes()==b'rendered'


def test_render_failure_keeps_dub_and_retry_skips_tts(tmp_path,monkeypatch):
    from app.services import pipeline_service as api
    h,d,video=fixture(tmp_path)
    monkeypatch.setattr(api,'history_manager',h);monkeypatch.setattr(api.settings,'OUTPUT_DIR',tmp_path)
    monkeypatch.setattr(api,'emit_event',lambda *a:None)
    calls=[]
    async def dub(*a):calls.append('dub')
    async def export(*a):pass
    async def burn(*a,**k):raise RuntimeError('render failed')
    service=api.PipelineService(dub_stage=dub,export_stage=export,burn_stage=burn)
    asyncio.run(service.run('t','en','voice',burn_subtitles=True))
    assert h.task['failed_stage']=='pipeline_rendering'
    assert h.task['dubbing_status']=='completed'
    assert calls==[]
    # Recover a task saved by the old build, which mislabeled Dub on render failure.
    h.task['dubbing_status']='failed'
    assert service._can_reuse_dubbing(h.task,'en','voice',1.)
    async def succeed(*a,**k):calls.append('render')
    service._burn_stage=succeed
    asyncio.run(service.run('t','en','voice',burn_subtitles=True))
    assert calls==['render']
    h.task.update(dubbing_status='failed',failed_stage='pipeline_rendering')
    original=h.task['dubbing_audio_path'];h.task['dubbing_audio_path']=str(video)
    assert not service._can_reuse_dubbing(h.task,'en','voice',1.)
    h.task['dubbing_audio_path']=original
    state=d.state(h.task,'en');state['speech']='changed'
    assert not service._can_reuse_dubbing(h.task,'en','voice',1.)

def test_render_progress_is_live_and_versioned(tmp_path, monkeypatch):
    import threading
    from app.services import video_burn_service as api
    h, d, video = fixture(tmp_path)
    h.task.update(pipeline_status='processing', pipeline_stage='pipeline_rendering')
    monkeypatch.setattr(api, 'history_manager', h)
    monkeypatch.setattr(api.settings, 'OUTPUT_DIR', tmp_path)
    monkeypatch.setattr(api.settings, 'TEMP_DIR', tmp_path/'temp')
    events = []; observed = threading.Event(); commands = []
    def emit(key, event):
        events.append(event)
        if event.get('progress') == 40: observed.set()
    monkeypatch.setattr(api, 'emit_event', emit)
    monkeypatch.setattr(api, 'select_encoder', lambda *a, **k: dict(codec='h264', encoder='libx264', bitrate=100000, software=True))
    service = api.VideoBurnService()
    monkeypatch.setattr(service, '_probe_video_profile', lambda *a: dict(width=320, height=180, duration=10, probed=False))
    monkeypatch.setattr(service, '_generate_ass', lambda *a: (tmp_path/'caption.ass', 10))
    class Process:
        returncode = 0
        def __init__(self, cmd, **kwargs):
            commands.append(cmd); Path(cmd[-1]).write_bytes(b'rendered')
            self.stderr = io.BytesIO(b'out_time=00:00:04.000000\nprogress=continue\n')
        def wait(self):
            assert observed.wait(1), 'render progress must arrive before process completes'
            return 0
    monkeypatch.setattr(api.subprocess, 'Popen', Process)
    service.burn('t', False, True, {}, 'en', str(video), 'dubbing_video_path')
    progress = next(e for e in events if e.get('progress') == 40)
    assert type(progress['state_revision']) is int
    assert progress['progress_percent'] == 40
    assert progress['pipeline_stage'] == 'pipeline_rendering'
    assert commands[0][commands[0].index('-progress')+1] == 'pipe:2'
    assert '-nostats' in commands[0]
