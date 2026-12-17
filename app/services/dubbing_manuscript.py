"""Generate independent spoken translations from coherent source utterances."""
import re
from uuid import uuid4

from app.services.asr_cleanup import fragmented_echoes
from app.services.dub_dialogue import media_anchors, reflow

from app.core.schemas import TranscriptionResult
from app.services.dubbing_documents import DocumentConflict, digest


def source_utterances(source, anchors=(), *, passages=False):
    groups = []
    echoes = fragmented_echoes(source['segments'])
    for index, row in enumerate(source['segments']):
        if index in echoes or not row['text'].strip():
            continue
        previous = groups[-1] if groups else None
        # Correct only strong ASR suffix/prefix echoes with actual timestamp overlap.
        # Never modify the stored source, or infer repetition from edited speech.
        if (previous and previous['end'] - row['start'] >= .5
                and not previous.get('source_text_edited') and not row.get('source_text_edited')):
            words = previous['text'].split()
            following = row['text'].split()
            def normalized(tokens):
                return [w.casefold().strip('.,!?;:') for w in tokens]
            for size in range(min(len(words)-1, len(following)), 5, -1):
                if normalized(words[-size:]) == normalized(following[:size]) and row['start'] > previous['start']:
                    previous.update(text=' '.join(words[:-size]), end=row['start'])
                    break
        join = previous and not re.search(r'[.!?。！？]["\u201d\u2019\x27]*$', previous['text'].strip())
        if passages and previous and not join:
            # A short standalone caption can share its context with the next one.
            join = (len(previous['source_indices']) == 1 and previous['end'] - previous['start'] <= 5
                    and row['start'] - previous['end'] <= .4)
        join = (join and row['start'] - previous['end'] <= .8
                and row['end'] - previous['start'] <= 18
                and len(previous['text']) + len(row['text']) <= 400)
        if join and any(previous['start'] < cut <= row['start'] + .3 for cut in anchors):
            join = False
        if join:
            previous.update(end=max(previous['end'], row['end']), text=previous['text'].rstrip() + ' ' + row['text'].lstrip(),
                            source_text_edited=previous.get('source_text_edited', False) or row.get('source_text_edited', False))
            previous['source_indices'].append(index)
        else:
            groups.append({**row, 'source_indices': [index]})
    return groups


async def generate_from_source(documents, key, lang, expected, *, translator=None, checked_task=None):
    task = checked_task if checked_task is not None else documents.task(key)
    state = documents.state(task, lang)
    if state.get('revision', '0') != expected:
        raise DocumentConflict('Manuscript changed')
    source = documents.load(task.get('transcription_path'))
    from app.core.config import settings
    chapters = media_anchors(task.get('source_path'), settings.ffmpeg_path, chapters_only=True)
    groups = source_utterances(source, chapters, passages=lang != "source")
    if not groups:
        raise ValueError('No source speech available')
    grouped = TranscriptionResult(**{**source, 'segments': groups})
    from app.services.translation_service import translation_service
    aliases = {'english': 'en', 'chinese': 'zh', 'japanese': 'ja', 'korean': 'ko'}
    target_code = aliases.get(lang.lower(), lang.lower())
    source_code = aliases.get(source['language'].lower(), source['language'].lower())
    from app.core.events import emit_persisted_event
    translating = lang != 'source' and source_code != target_code
    restore = {field: task.get(field) for field in ('status', 'pipeline_stage', 'gpu_stage', 'progress_percent', 'message')}
    original_pipeline_status = task.get('pipeline_status')
    async def progress(done, total):
        nonlocal task
        percent = min(99, max(0, int(done * 100 / total))) if total else 0
        task = documents.commit(task, dict(status='translating', pipeline_stage='pipeline_translating',
            gpu_stage='llm', progress_percent=percent, message=f'{done}/{total}' if total else 'translating'))
        emit_persisted_event(key, task, history=documents.history)
    try:
        if translating:
            await progress(0, 0)
            result = await (translator or translation_service).translate_full_result(
                grouped, lang, fit_to_duration=True, progress_callback=progress)
        else:
            result = grouped
        if len(result.segments) != len(groups):
            raise ValueError('Spoken translation does not match source utterances')
        if any(not row.text.strip() or row.text.startswith('[Translation failed') for row in result.segments):
            raise ValueError('Spoken translation failed; manuscript was not replaced')
        data = result.model_dump()
        data['segments'] = [part for row, group in zip(data['segments'], groups)
                            for part in reflow(row, group)]
        path = documents.snapshot(task, data)
        published = documents.publish(task, lang, {**state, 'revision': uuid4().hex, 'path': path,
            'speech': digest([r['text'] for r in data['segments']]),
            'nominal': digest([[r['start'], r['end']] for r in data['segments']]),
            'source_fingerprint': digest(source), 'origin': 'source_utterances', 'upstream': None,
            'audio_speech': None, 'audio_nominal': None, 'video_path': None, 'timing': None, 'run': None,
            'history': [*state.get('history', []), path]}, [path], fields={
                'compression_request': None, 'compression_attempts': 0, 'dubbing_review': None,
                **({'status': 'awaiting_dubbing_edit', 'pipeline_status': 'awaiting_dubbing_edit', 'dubbing_status': 'stale'} if original_pipeline_status == 'awaiting_compression' else {}),
                **({'status': 'translating', 'progress_percent': 100} if translating else {})})
        emit_persisted_event(key, published, history=documents.history, dubbing_manuscript_ready=True)
        task = published
        if translating:
            if original_pipeline_status == 'awaiting_compression':
                restore.update(status='awaiting_dubbing_edit', pipeline_stage=None, gpu_stage=None, progress_percent=0)
            task = documents.commit(task, restore)
            emit_persisted_event(key, task, history=documents.history)
        return documents.read(key, lang, 'dubbing')
    except Exception as exc:
        if translating:
            try:
                failed = documents.commit(task, dict(status='failed', pipeline_stage='pipeline_translating',
                    gpu_stage=None, failed_stage='pipeline_translating', message=str(exc)))
                emit_persisted_event(key, failed, history=documents.history)
            except DocumentConflict:
                pass
        raise
