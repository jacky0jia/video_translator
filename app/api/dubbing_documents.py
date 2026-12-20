from typing import Literal
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile
from zlib import error as CompressionError

from fastapi import APIRouter, HTTPException, Response, UploadFile
from pydantic import BaseModel, ConfigDict

from app.services import proofreading
from app.api.tasks import _ensure_tasks_idle
from app.core.output_paths import to_output_url
from app.core.config import settings
from app.core.history import history_manager
from app.services.dubbing_documents import DocumentConflict, Documents, digest


router = APIRouter(prefix="/tasks/{task_id}/documents/{language}")
Context = Literal["translation", "dubbing"]


class Revision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: str


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    index: int
    source_text: str | None = None
    target_text: str | None = None
    confirm_characters: bool = False
    start: float | None = None
    end: float | None = None


class Save(Revision):
    rows: list[Edit]


def check_idle(task, action):
    try:
        _ensure_tasks_idle([task], action=action)
    except HTTPException as exc:
        if exc.status_code == 409:
            raise HTTPException(409, exc.detail, headers={'X-Document-Error-Code': 'busy'}) from exc
        raise


def conflict(documents, task_id, exc):
    check_idle(documents.task(task_id), 'editing documents')
    raise HTTPException(409, str(exc), headers={'X-Document-Error-Code': 'revision_conflict'}) from exc


def perform(task_id, method, *args, write=False):
    documents = Documents(history_manager, settings.OUTPUT_DIR)
    try:
        kwargs = {}
        if write:
            task = documents.task(task_id)
            check_idle(task, "editing documents")
            kwargs["checked_task"] = task
        result = getattr(documents, method)(task_id, *args, **kwargs)
        for field in ("audio_path", "video_path"):
            if result.get(field):
                result[field] = to_output_url(documents.path(result[field]))
        return result
    except DocumentConflict as exc:
        conflict(documents, task_id, exc)
    except LookupError as exc:
        raise HTTPException(404, "Document unavailable") from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/{context}")
def read(task_id: str, language: str, context: Context):
    return perform(task_id, "read", language, context)


@router.put("/{context}")
def save(task_id: str, language: str, context: Context, request: Save):
    edits = [row.model_dump(exclude_unset=True) for row in request.rows]
    return perform(task_id, "save", language, context, request.expected_revision, edits, write=True)


@router.post("/dubbing/from-translation")
def from_translation(task_id: str, language: str, request: Revision):
    return perform(task_id, "from_translation", language, request.expected_revision, write=True)


@router.post('/dubbing/from-source')
async def from_source(task_id: str, language: str, request: Revision):
    from app.services.dubbing_manuscript import generate_from_source
    documents = Documents(history_manager, settings.OUTPUT_DIR)
    task = documents.task(task_id)
    check_idle(task, 'generating dubbing manuscript')
    try:
        return await generate_from_source(documents, task_id, language, request.expected_revision, checked_task=task)
    except DocumentConflict as exc:
        conflict(documents, task_id, exc)
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc


ProofFormat = Literal['xlsx', 'json', 'srt']


def proof_document(task_id, language, context, revision):
    view = perform(task_id, 'read', language, context)
    if not view['rows'] or language == 'source' or view['revision'] != revision:
        raise HTTPException(409, 'version')
    tag = 'proof-' + context + '-' + digest([task_id, language, context, revision, view['rows']])[:24]
    return tag, view


@router.get('/{context}/proof/{fmt}')
def download_proof(task_id: str, language: str, context: Context, fmt: ProofFormat, revision: str):
    tag, view = proof_document(task_id, language, context, revision)
    try:
        data = proofreading.export_file(tag, view, fmt)
    except ValueError as exc:
        raise HTTPException(400, 'size') from exc
    return Response(data, media_type='application/octet-stream', headers={
        'Content-Disposition': f'attachment; filename="{tag}.{fmt}"', 'Cache-Control': 'no-store'})


@router.post('/{context}/proof/{fmt}')
def preview_proof(task_id: str, language: str, context: Context, fmt: ProofFormat, revision: str,
                  file: UploadFile):
    tag, view = proof_document(task_id, language, context, revision)
    raw = file.file.read(proofreading.MAX_BYTES + 1)
    if len(raw) > proofreading.MAX_BYTES:
        raise HTTPException(413, 'size')
    try:
        edits = proofreading.changes(tag, view, file.filename or '', raw, fmt)
    except (ValueError, KeyError, BadZipFile, ParseError, RuntimeError, CompressionError, EOFError) as exc:
        reason = str(exc)
        raise HTTPException(400, reason if reason in {'size', 'rows', 'version', 'formula', 'locked', 'empty'}
                            else 'invalid') from exc
    return {'revision': revision, 'rows': edits}
