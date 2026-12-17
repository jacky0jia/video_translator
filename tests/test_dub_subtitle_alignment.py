import pytest
from test_independent_documents import History
from app.services.dubbing_documents import Documents, DocumentConflict
from app.services import video_burn_service as burn_module
from app.services.dub_subtitle_alignment import align_group
from app.services.dub_subtitle_alignment import fingerprint
from app.services.video_burn_service import VideoBurnService
from app.core.schemas import TranscriptionResult, TranscriptionSegment


def test_second_row_uses_spoken_boundary():
    assert align_group(["制造商", "八天后，"], [
        ("制造商", 3.68, 4.04), ("八", 4.04, 4.20), ("天后", 4.20, 4.44),
    ]) == [(3.68, 4.04), (4.04, 4.44)]


def test_numpy_alignment_timestamps_publish_as_valid_document_intervals(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    import numpy as np
    from app.services.dub_subtitle_alignment import measure_groups
    model = tmp_path / 'model'; model.mkdir(); (model / 'model.bin').touch()
    class Whisper:
        def __init__(self, *args, **kwargs): pass
        def transcribe(self, *args, **kwargs):
            word = SimpleNamespace(word='hello', start=np.float64(.2), end=np.float64(.8))
            return [SimpleNamespace(words=[word])], None
    monkeypatch.setitem(sys.modules, 'faster_whisper', SimpleNamespace(WhisperModel=Whisper))
    result = TranscriptionResult(video_source='', language='en', segments=[
        TranscriptionSegment(start=0, end=1, text='hello', confidence=1)])
    script = tmp_path / 'script.json'; script.write_text(result.model_dump_json())
    documents = Documents(History(dict(task_id='t', translations={'en':str(script)})), tmp_path)
    run = documents.begin_generation('t', 'en', {})
    audio = tmp_path / 'a.wav'; audio.write_bytes(b'fixture')
    corrections = measure_groups(result, [((0,), audio, 2.)], model, 'en', lambda: None)
    index, start, end = corrections[0][0]
    documents.publish_generation('t', 'en', run, audio=audio,
        rows=[dict(index=index,start=start,end=end,precision='forced')])
    assert type(start) is float and type(end) is float
    assert documents.read('t','en','dubbing')['rows'][0]['start'] == 2.2


def test_ambiguous_or_missing_boundary_keeps_group_unchanged():
    assert align_group(["八", "天后"], [("八天后", 4.04, 4.44)]) is None
    assert align_group(["八天后", "下一句"], [("八天后", 4.04, 4.44)]) is None
    assert align_group(["八", "天"], [("八", 5, 6), ("天", 4, 5)]) is None


def test_only_dubbed_ass_uses_matching_corrections(tmp_path, monkeypatch):
    result = TranscriptionResult(video_source='', language='zh', segments=[
        TranscriptionSegment(start=0, end=6.64, text='制造商', confidence=1),
        TranscriptionSegment(start=6.64, end=11.78, text='八天后', confidence=1),
        TranscriptionSegment(start=4.8, end=6, text='下一条', confidence=1),
    ])
    script = tmp_path / "script.json"
    script.write_text(result.model_dump_json(), encoding="utf-8")
    history = History(dict(task_id="demo", target_lang="zh", translation_path=str(script), translations={"zh":str(script)}))
    documents = Documents(history, tmp_path)
    run = documents.begin_generation("demo", "zh", {})
    audio = tmp_path / "audio.wav"; audio.write_bytes(b"a")
    documents.publish_generation("demo", "zh", run, audio=audio, rows=[
        dict(index=0,start=0,end=4.04),dict(index=1,start=4.04,end=4.44),dict(index=2,start=4.8,end=6)])
    monkeypatch.setattr(burn_module, "history_manager", history)
    monkeypatch.setattr(burn_module.settings, "OUTPUT_DIR", tmp_path)
    task = history.get_task("demo")
    service = VideoBurnService()
    monkeypatch.setattr(service, '_load_transcription', lambda path: result)
    def render(dubbed):
        path, _ = service._generate_ass(task, False, True, {}, tmp_path, dubbed=dubbed)
        return path.read_text(encoding='utf-8-sig')
    assert '0:00:04.04,0:00:04.44' in render(True)
    assert '0:00:06.64' in render(False)
    view = documents.read("demo", "zh", "dubbing")
    documents.save("demo", "zh", "dubbing", view["revision"], [dict(index=0,target_text="changed")])
    with pytest.raises(DocumentConflict):
        render(True)
    assert result.segments[1].start == 6.64
