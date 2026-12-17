from app.core.events import task_event_snapshot

def test_artifact_snapshot_token_changes_without_manuscript_edit_and_hides_paths():
    state={'path':'private/script.json','revision':'same','audio_id':'first','speech':'s','nominal':'n','audio_speech':'s','audio_nominal':'n','audio_path':'private/audio.wav'}
    task={'dubbing_documents':{'Chinese':state}}
    first=task_event_snapshot(task)['dubbing_artifact_revisions']['Chinese']
    state['audio_id']='second'
    second=task_event_snapshot(task)['dubbing_artifact_revisions']['Chinese']
    assert first!=second
    state['raw_video_path']='private/mux.mp4'
    third=task_event_snapshot(task)['dubbing_artifact_revisions']['Chinese']
    assert third!=second
    state['timing']='private/timing.json'
    timing=task_event_snapshot(task)['dubbing_artifact_revisions']['Chinese']
    assert timing!=third
    state['exports_revision']='new-export'
    exports=task_event_snapshot(task)['dubbing_artifact_revisions']['Chinese']
    assert exports!=timing
    state['audio_speech']=None
    assert task_event_snapshot(task)['dubbing_artifact_revisions']['Chinese']!=exports
    assert 'private' not in str(task_event_snapshot(task))


def test_api_reconnect_snapshot_includes_current_document_and_artifact_tokens():
    from app.api.tasks import _task_event_snapshot
    state={'path':'private/script.json','revision':'same','audio_id':'new','raw_video_path':'private/raw.mp4'}
    task={'state_revision':42,'dubbing_documents':{'Chinese':state}}
    snapshot=_task_event_snapshot(task)
    assert snapshot==task_event_snapshot(task)
    assert snapshot['dubbing_manuscript_revisions']=={'Chinese':'same'}
    assert snapshot['dubbing_artifact_revisions']['Chinese']
    assert 'private' not in str(snapshot)
