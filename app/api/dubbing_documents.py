from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict

from app.api.tasks import _ensure_tasks_idle
from app.core.output_paths import to_output_url
from app.core.config import settings
from app.core.history import history_manager
from app.services.dubbing_documents import DocumentConflict, Documents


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
