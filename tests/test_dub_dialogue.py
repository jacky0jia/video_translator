from types import SimpleNamespace as Row

from app.services.dub_dialogue import plan_dialogue, reflow, boundary_gap
from app.services.dubbing_manuscript import source_utterances


def test_long_sentence_can_be_reflowed_without_losing_link_or_decimal():
    source = dict(text="The test.", source_indices=[3, 4])
    row = dict(text="这是一个很长的测试句子，需要保留全部重要的事实。第二句说明提升了95.5%，而不是其他数字。", start=2, end=13)
    parts = reflow(row, source)
    assert len(parts) == 2
    assert all(p['source_indices'] == [3, 4] for p in parts)
    assert ''.join(p['text'] for p in parts) == row['text']
    assert parts[0]['end'] == parts[1]['start']
    assert parts[0]['start'] == 2 and parts[-1]['end'] == 13


def test_overlapping_transcript_echo_is_removed_only_from_dub_input():
    rows = [dict(start=0,end=9,text='First result. The small file wins overall in 6.5 minutes.'),
            dict(start=6,end=11,text='The small file wins overall in 6.5 minutes against seven.')]
    groups = source_utterances({'segments':rows})
    assert sum(g['text'].count('small file') for g in groups) == 1
    assert rows[0]['text'].endswith('6.5 minutes.')
    rows[0]['source_text_edited'] = True
    assert sum(g['text'].count('small file') for g in source_utterances({'segments':rows})) == 2


def test_local_burst_uses_bounded_speed_and_reduces_total_wait():
    rows = [Row(start=i*10, end=i*10+10, text='完整的一句。') for i in range(12)]
    seconds = [11.0]*12
    seconds[5] = 18
    plan = plan_dialogue(rows, seconds, 120, 1.6)
    assert plan and min(plan.rates) < max(plan.rates)
    assert max(plan.rates) - min(plan.rates) <= .100001
    assert max(plan.rates) <= 1.6
    assert plan.positions[-1][1] <= 120.00001
    assert all(abs(a-r.start) <= 1.50001 for (a,b),r in zip(plan.positions,rows))
    assert all(b <= c for (_,b),(c,_) in zip(plan.positions,plan.positions[1:]))


def test_unfinished_phrase_gets_short_pause_and_respects_long_silence():
    rows = [Row(start=0,end=4,text='人工'),Row(start=4,end=7,text='智能。'),Row(start=12,end=15,text='新章节。')]
    plan = plan_dialogue(rows, [2,3,3], 16, 1.6)
    assert plan.positions[1][0]-plan.positions[0][1] < .16
    assert plan.positions[2][0] == 12
    assert boundary_gap('人工') < boundary_gap('可以，') < boundary_gap('完成。')
    assert plan_dialogue(rows, [30,3,3], 16, 1.6) is None


def test_explicit_cut_prevents_early_start():
    rows = [Row(start=0,end=4,text='继续'), Row(start=4,end=8,text='说明。',anchor=True)]
    assert plan_dialogue(rows,[2,3],9,1.6).positions[1][0] == 4


def test_short_sentences_can_share_a_passage_but_not_across_chapters():
    source = dict(segments=[dict(start=0,end=3,text='This is it.'),
                            dict(start=3.1,end=6,text='Now we know.')])
    assert len(source_utterances(source, passages=True)) == 1
    assert len(source_utterances(source, [3], passages=True)) == 2


def test_source_sentences_remain_readable_after_reflow():
    source = dict(text="This is the first complete sentence. This is the second.", source_indices=[2,3])
    row = dict(text="这是第一句话，我们可以把这句话完整地说完。接下来再用另一句话介绍第二个完全不同的观点。",start=0,end=10)
    parts = reflow(row, source)
    assert [part["source_text"] for part in parts] == ["This is the first complete sentence.", "This is the second."]


def test_adaptive_timeline_uses_per_group_rates_and_preserves_indexes(tmp_path, monkeypatch):
    from app.services.dubbing_service import DubbingService
    service = DubbingService.__new__(DubbingService)
    service.ffmpeg_path = 'ffmpeg'
    rows = [Row(start=i*10,end=i*10+10,text='One.',segment_indices=(i,)) for i in range(12)]
    files = [tmp_path / str(i) for i in range(12)]
    rates = []
    monkeypatch.setattr(service, '_probe_duration', lambda f: 18 if f.name == '5' else 11)
    monkeypatch.setattr(service, '_normalize_natural_audio', lambda f, dst, rate: rates.append(rate))
    monkeypatch.setattr(service, '_write_silence', lambda *args: None)
    monkeypatch.setattr(service, '_run_ffmpeg', lambda *args: None)
    service._build_timeline(rows, files, 120, tmp_path, provider='qwen')
    assert len(rates) == 12 and rates[5] > min(rates)
    assert max(rates) <= min(rates) + .100001


def test_detected_scene_and_chapter_boundaries(tmp_path, monkeypatch):
    from app.services.dub_dialogue import media_anchors
    from app.services.dubbing_service import DubbingService
    exe, video = tmp_path/'ffmpeg', tmp_path/'movie.mp4'
    exe.touch()
    video.touch()
    def run(cmd, **kwargs):
        return Row(stdout='{"chapters":[{"start_time":"7"}]}' if 'chapter=start_time' in cmd
                   else 'frame:0 pts:8400 pts_time:8.4')
    monkeypatch.setattr('app.services.dub_dialogue.subprocess.run', run)
    marks = media_anchors(video, exe)
    assert marks == {7., 8.4}
    rows = [Row(start=4,end=7,text='One'), Row(start=7,end=9,text='phrase.')]
    grouped = DubbingService.__new__(DubbingService)._group_segments_for_dubbing(rows, marks)
    assert len(grouped) == 2 and grouped[1].anchor


def test_only_existing_interior_pauses_can_absorb_wait(tmp_path):
    import wave
    import numpy as np
    from app.services.dub_dialogue import redistribute_wait
    audio = tmp_path/'speech.wav'
    phrase = np.full(500, 2500, dtype='<i2')
    silence = np.zeros(300, dtype='<i2')
    original = np.concatenate([silence, phrase, silence, phrase, silence, phrase, silence])
    with wave.open(str(audio), 'wb') as w:
        w.setparams((1, 2, 1000, 0, 'NONE', 'NONE'))
        w.writeframes(original.tobytes())
    assert redistribute_wait(audio, .2) == 0
    assert redistribute_wait(audio, .6) == .6
    with wave.open(str(audio)) as w:
        output = np.frombuffer(w.readframes(w.getnframes()),dtype='<i2')
    assert np.array_equal(original[original!=0],output[output!=0])
    assert len(output) == len(original)+600
    assert np.flatnonzero(output)[0] == 300
    assert np.flatnonzero(output)[-1] == len(output)-301


def test_cut_inside_overlapping_speech_does_not_force_uniform_fallback():
    rows = [Row(start=0, end=6.7, text="Opening."),
            Row(start=6.8, end=11.24, text="This is a complete sentence."),
            Row(start=8.14, end=9.98, text="Next.", anchor=True),
            Row(start=11.8, end=16., text="New scene.")]
    plan = plan_dialogue(rows, [4., 4.88, 1.92, 3.], 16., 1.6)
    assert plan and plan.positions[2][0] >= plan.positions[1][1]
    assert plan.positions[3][0] == 11.8


def test_bounded_recovery_uses_following_room_before_compression(tmp_path, monkeypatch):
    from app.services.dubbing_service import DubbingService
    # The final long window absorbs the accumulated delay of two short ones.
    edges = [0, 2.134, 6.647, 11.451, 16.546, 23.054, 26.719, 37.974, 45]
    rows = [Row(start=a, end=b, text="Speech.", segment_indices=(i,))
            for i, (a, b) in enumerate(zip(edges, edges[1:]))]
    seconds = [2.96, 7.52, 7.84, 10.08, 10.317, 5.909, 11.12, 6]
    assert plan_dialogue(rows, seconds, 45, 1.6) is None
    plan = plan_dialogue(rows, seconds, 45, 1.6, recover=True)
    assert plan and plan.positions[-1][0] == rows[-1].start
    assert 1.5 < max(a-r.start for (a, _), r in zip(plan.positions, rows)) <= 2.500001
    assert all(b <= c for (_, b), (c, _) in zip(plan.positions, plan.positions[1:]))
    assert max(plan.rates) <= 1.6
    service = DubbingService.__new__(DubbingService)
    service.ffmpeg_path = 'ffmpeg'
    rates = []
    monkeypatch.setattr(service, '_probe_duration', lambda f: seconds[int(f.name)])
    monkeypatch.setattr(service, '_normalize_natural_audio', lambda f, dst, rate: rates.append(rate))
    monkeypatch.setattr(service, '_write_silence', lambda *args: None)
    monkeypatch.setattr(service, '_run_ffmpeg', lambda *args: None)
    service._build_timeline(rows, [tmp_path / str(i) for i in range(len(rows))],
                            45, tmp_path, provider="qwen")
    assert rates == plan.rates


def test_recovery_cannot_cross_a_cut_pause_or_video_end_or_persist():
    rows = [Row(start=0, end=2, text="A."), Row(start=2, end=9, text="B.")]
    assert plan_dialogue(rows, [4, 1], 9, 1, recover=True)
    assert not plan_dialogue(rows, [4, 1], 5, 1, recover=True)
    assert not plan_dialogue(rows, [5, 1], 9, 1, recover=True)
    rows[1].anchor = True
    assert not plan_dialogue(rows, [4, 1], 9, 1, recover=True)
    rows[1].anchor = False
    rows[1].start = 4
    assert not plan_dialogue(rows, [4, 1], 9, 1, recover=True)
    rows = [Row(start=i*2, end=i*2+2, text="A.") for i in range(6)]
    assert not plan_dialogue(rows, [4, 1.8, 1.8, 1.8, .5, .5], 12, 1, recover=True)
