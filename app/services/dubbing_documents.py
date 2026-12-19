"""Immutable subtitle documents published through the task history compare-and-swap."""
import hashlib
import json
import math
from pathlib import Path
from uuid import uuid4

from app.services.translation_quality import suspicious_translation


class DocumentConflict(ValueError):
    pass


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False).encode()).hexdigest()


def check_times(start, end):
    if not all(type(x) in (float, int) and math.isfinite(x) for x in (start, end)) or not 0 <= start < end:
        raise ValueError("Invalid subtitle interval")


class Documents:
    def __init__(self, history, root):
        self.history = history
        self.root = Path(root).resolve()

    def task(self, key):
        task = self.history.get_task(key)
        if not task:
            raise LookupError("Task not found")
        return task

    def path(self, value):
        if not value:
            raise ValueError("Subtitle file unavailable")
        path = Path(value).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("Unexpected subtitle location")
        return path

    def load(self, value):
        return json.loads(self.path(value).read_text(encoding="utf-8-sig"))

    def translation(self, task, lang):
        if lang == "source":
            return self.load(task.get("transcription_path"))
        value = (task.get("translations") or {}).get(lang)
        if not value and task.get("target_lang") == lang:
            value = task.get("translation_path")
        return self.load(value)

    def snapshot(self, task, data):
        folder = self.path(self.root / "documents" / digest(task["task_id"]))
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (uuid4().hex + ".json")
        # This unique path is unreachable from task history until commit.
        path.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        return str(path)

    def commit(self, task, fields, created=()):
        try:
            result = self.history.compare_and_update_task(task["task_id"], task.get("state_revision", 0), fields)
            if not result:
                raise DocumentConflict("Task changed; reload the document")
        except Exception:
            for path in created:
                self.path(path).unlink(missing_ok=True)
            raise
        return result

    def state(self, task, lang):
        return (task.get("dubbing_documents") or {}).get(lang, {})

    def publish(self, task, lang, state, created=(), fields=None):
        previous = self.state(task, lang)
        artifacts = set(previous.get("artifact_history", []))
        artifacts.update(state.get(name) for name in ("audio_path", "video_path", "raw_video_path") if state.get(name))
        artifacts.update((state.get("subtitle_outputs") or {}).values())
        if artifacts:
            state = {**state, "artifact_history": sorted(artifacts)}
        if previous.get("revision") and previous.get("revision") != state.get("revision"):
            archived = {k: v for k, v in previous.items() if k not in ("history", "versions", "run")}
            state = {**state, "versions": [*previous.get("versions", []), archived]}
        fields = dict(fields or {})
        fields["dubbing_documents"] = {**(task.get("dubbing_documents") or {}), lang: state}
        return self.commit(task, fields, created)

    def from_translation(self, key, lang, expected, *, checked_task=None):
        from app.services.translation_review_service import TranslationReviewService
        task = checked_task if checked_task is not None else self.task(key)
        state = self.state(task, lang)
        if state.get("revision", "0") != expected:
            raise DocumentConflict("Manuscript changed")
        if (task.get("translation_reviews") or {}).get(lang) and not TranslationReviewService(self.history).is_approved(key, lang):
            raise DocumentConflict("Translation needs review")
        data = self.translation(task, lang)
        for row in data["segments"]:
            check_times(row["start"], row["end"])
        spoken = digest([r["text"] for r in data["segments"]])
        nominal = digest([[r["start"], r["end"]] for r in data["segments"]])
        path = self.snapshot(task, data)
        self.publish(task, lang, {**state, "revision": uuid4().hex, "path": path,
                     "speech": spoken, "nominal": nominal, "upstream": digest(data), "timing": None, "run": None,
                     "audio_speech": None, "audio_nominal": None, "video_path": None,
                     "history": [*state.get("history", []), path]}, [path])
        return self.read(key, lang, "dubbing")

    def read(self, key, lang, context):
        return self._view(self.task(key), lang, context)

    def _view(self, task, lang, context):
        state = self.state(task, lang)
        source = None
        changed = False
        times = {}
        if context == "translation":
            data = self.translation(task, lang)
            if task.get("transcription_path"):
                source = self.load(task["transcription_path"])
            revision = digest([data, source])
        elif context == "dubbing":
            data = self.load(state["path"]) if state.get("path") else {"segments": []}
            revision = state.get("revision", "0")
            if state.get("upstream") and task.get("transcription_path") and any(
                    "source_text" not in row for row in data["segments"]):
                try:
                    source = self.load(task["transcription_path"])
                except (OSError, ValueError):
                    source = None
            if state.get("upstream"):
                try:
                    changed = state["upstream"] != digest(self.translation(task, lang))
                except (OSError, ValueError):
                    changed = True
            if state.get("timing"):
                overlay = self.load(state["timing"])
                if overlay["audio"] != state.get("audio_id") or overlay["path"] != state["path"]:
                    raise DocumentConflict("Subtitle timing is stale")
                times = {row["index"]: row for row in overlay["rows"]}
        else:
            raise ValueError("Unknown document context")
        rows = []
        for i, row in enumerate(data["segments"]):
            span = times.get(i, row)
            item = dict(index=i, target_text=row["text"], start=span["start"], end=span["end"])
            if "precision" in span:
                item["precision"] = span["precision"]
            if context == 'dubbing' and 'source_text' in row:
                item['source_text'] = row['source_text']
                item['source_indices'] = row.get('source_indices', [i])
            if source and "source_text" not in item and i < len(source["segments"]):
                item["source_text"] = source["segments"][i]["text"]
            if (suspicious_translation(item.get("source_text"), row["text"], lang)
                    and (state.get("confirmed_characters", {}).get(str(i)) if context == "dubbing"
                         else row.get("confirmed_characters")) != digest([lang, row["text"]])):
                item["character_review"] = True
            rows.append(item)
        audio = "missing"
        if state.get("audio_id"):
            audio = "current" if (state.get("audio_speech"), state.get("audio_nominal")) == (state.get("speech"), state.get("nominal")) else "stale"
        elif task.get("dubbing_audio_path") and (task.get("target_lang") == lang or (not task.get("target_lang") and list(task.get("translations") or {}) == [lang])):
            audio = "unknown"
        return dict(revision=revision, rows=rows, upstream_changed=changed, audio_status=audio,
                    audio_path=state.get("audio_path"), video_path=state.get("video_path"))

    def save(self, key, lang, context, expected, edits, *, checked_task=None):
        task = checked_task if checked_task is not None else self.task(key)
        view = self._view(task, lang, context)
        if view["revision"] != expected:
            raise DocumentConflict("Document changed")
        state = self.state(task, lang)
        dubbing = context == "dubbing"
        data = self.load(state.get("path")) if dubbing else self.translation(task, lang)
        source = self.load(task["transcription_path"]) if not dubbing and task.get("transcription_path") else None
        seen = set()
        timing = False
        spoken = False
        confirmed = False
        source_changed = False
        original = digest(data)
        for edit in edits:
            i = edit.get("index")
            if type(i) is not int or not 0 <= i < len(view["rows"]) or i in seen:
                raise ValueError("Invalid or duplicate row")
            seen.add(i)
            row = data["segments"][i]
            if "source_text" in edit:
                if dubbing or not source or not isinstance(edit["source_text"], str):
                    raise ValueError("Source cannot be edited here")
                if source["segments"][i]["text"] != edit["source_text"]:
                    source_changed = True
                    source["segments"][i].update(text=edit["source_text"], source_text_edited=True)
            if "target_text" in edit:
                if not dubbing and lang == "source":
                    raise ValueError("Source translation has no editable target text")
                if not isinstance(edit["target_text"], str):
                    raise ValueError("Invalid target text")
                spoken |= row["text"] != edit["target_text"]
                if row["text"] != edit["target_text"]:
                    row.pop("confirmed_characters", None)
                row["text"] = edit["target_text"]
            if edit.get("confirm_characters"):
                if not view["rows"][i].get("character_review") or row["text"] != view["rows"][i]["target_text"]:
                    raise ValueError("Confirm only unchanged flagged text")
                token = digest([lang, row["text"]])
                if dubbing:
                    state = {**state, "confirmed_characters": {**state.get("confirmed_characters", {}), str(i): token}}
                else:
                    row["confirmed_characters"] = token
                confirmed = True
            if "start" in edit or "end" in edit:
                check_times(edit.get("start"), edit.get("end"))
                changes = dict(start=edit["start"], end=edit["end"])
                displayed = view["rows"][i]
                if all(displayed[k] == value for k, value in changes.items()):
                    continue
                view["rows"][i].update(changes)
                timing = True
                if not dubbing:
                    row.update(changes)
                    if source:
                        source_changed = True
                        source["segments"][i].update(changes)
        if dubbing and timing and (spoken or view["audio_status"] != "current"):
            raise DocumentConflict("Timing edits require unchanged current audio")
        created = []
        fields = {}
        if dubbing:
            if spoken:
                path = self.snapshot(task, data)
                created.append(path)
                state = {**state, "path": path, "speech": digest([r["text"] for r in data["segments"]]), "timing": None, "run": None,
                         "audio_speech": None, "audio_nominal": None, "video_path": None,
                         "history": [*state["history"], path]}
            if timing:
                rows = [{k: r[k] for k in ("index", "start", "end", "precision") if k in r} for r in view["rows"]]
                path = self.snapshot(task, dict(path=state["path"], audio=state["audio_id"], rows=rows))
                created.append(path)
                state = {**state, "timing": path, "video_path": None}
            if spoken or timing or confirmed:
                self.publish(task, lang, {**state, "revision": uuid4().hex}, created)
        else:
            updates = {}
            if lang != "source" and original != digest(data):
                updates[lang] = data
            if timing:
                for other, value in (task.get("translations") or {}).items():
                    if other == lang:
                        continue
                    other_data = self.load(value)
                    for edit in edits:
                        if "start" in edit:
                            index = edit["index"]
                            if index >= len(other_data["segments"]):
                                raise ValueError("Translation row missing")
                            other_data["segments"][index].update(start=edit["start"], end=edit["end"])
                    updates[other] = other_data
            protected = {}
            legacy = any(task.get(k) for k in ("dubbing_audio_path", "dubbing_video_path", "dubbing_review"))
            if legacy and (updates or source_changed):
                for other in set(updates) | {lang}:
                    previous = self.state(task, other)
                    if not previous.get("path") and not previous.get("legacy_candidate"):
                        old = self.snapshot(task, self.translation(task, other))
                        created.append(old)
                        protected[other] = {**previous, "legacy_candidate": old}
            if protected:
                fields["dubbing_documents"] = {**(task.get("dubbing_documents") or {}), **protected}
            for language, updated in updates.items():
                path = self.snapshot(task, updated)
                created.append(path)
                fields.setdefault("translations", dict(task.get("translations") or {}))[language] = path
                if task.get("target_lang") == language:
                    fields["translation_path"] = path
            if source_changed:
                fields["transcription_path"] = self.snapshot(task, source)
                created.append(fields["transcription_path"])
            if fields:
                fields["subtitle_outputs"] = {}
                fields["translation_subtitle_outputs"] = {}
                # Publish the pending review for precisely the saved immutable
                # documents in the same CAS. Continue confirms this version;
                # older clients must not approve a later edit.
                from app.services.translation_review_service import translation_fingerprint
                reviews = dict(task.get("translation_reviews") or {})
                affected = set(reviews) if source_changed else set(updates) & set(reviews)
                for language in affected:
                    reviews[language] = dict(review_id=uuid4().hex, status="pending",
                        fingerprint=translation_fingerprint({**task, **fields}, language))
                if affected:
                    fields["translation_reviews"] = reviews
                self.commit(task, fields, created)
        return self.read(key, lang, context)

    def ensure(self, key, lang):
        state = self.state(self.task(key), lang)
        if not state.get("path"):
            self.from_translation(key, lang, state.get("revision", "0"))
        return self.state(self.task(key), lang)["path"]

    def protect_legacy(self, key, lang):
        task = self.task(key)
        state = self.state(task, lang)
        if state.get("path") or state.get("legacy_candidate") or not any(
            task.get(name) for name in ("dubbing_audio_path", "dubbing_video_path", "dubbing_review")
        ):
            return
        path = self.snapshot(task, self.translation(task, lang))
        self.publish(task, lang, {**state, "legacy_candidate": path}, [path])

    def begin_generation(self, key, lang, options):
        self.ensure(key, lang)
        task = self.task(key)
        state = self.state(task, lang)
        review = [str(row["index"] + 1) for row in self._view(task, lang, "dubbing")["rows"]
                  if row.get("character_review")]
        if review:
            raise ValueError("请检查配音稿中的异常字符 / Review unexpected characters in dubbing rows: "
                             + ", ".join(review))
        run = dict(token=uuid4().hex, revision=state["revision"], script_path=state["path"],
                   inputs=digest([lang, self.load(state["path"]), options]))
        self.publish(task, lang, {**state, "run": run, "generation_options": options}, fields={"dubbing_generation_token": run["token"], "render_owner": None})
        return run

    def publish_generation(self, key, lang, run, *, audio=None, video=None, rows=None, fields=None):
        task = self.task(key)
        state = self.state(task, lang)
        if not run or state.get("run") != run or state["revision"] != run["revision"] or task.get("dubbing_generation_token") != run["token"]:
            raise DocumentConflict("Generation was superseded")
        state = dict(state)
        created = []
        if audio:
            path = self.path(audio)
            if not path.is_file():
                raise ValueError("Audio is unavailable")
            state.update(audio_path=str(path), audio_id=run["token"], audio_script=state["path"], audio_speech=state["speech"], audio_nominal=state["nominal"],
                         timing=None, video_path=None, raw_video_path=None)
        if video:
            path = self.path(video)
            if not path.is_file() or state.get("audio_id") != run["token"]:
                raise ValueError("Matching audio and video required")
            state["video_path"] = str(path)
            state["raw_video_path"] = str(path)
        if rows is not None:
            if state.get("audio_id") != run["token"]:
                raise DocumentConflict("Audio revision changed")
            count = len(self.load(state["path"])["segments"])
            if len(rows) != count or [r["index"] for r in rows] != list(range(count)):
                raise ValueError("Timing rows do not match manuscript")
            normalized = []
            for row in rows:
                check_times(row["start"], row["end"])
                normalized.append({k: row[k] for k in ("index", "start", "end", "precision") if k in row})
            path = self.snapshot(task, dict(path=state["path"], audio=state["audio_id"], rows=normalized))
            created.append(path)
            state["timing"] = path
        return self.publish(task, lang, state, created, fields)

    def generation_current(self, key, lang, run):
        task = self.task(key)
        state = self.state(task, lang)
        if not run or state.get("run") != run or state.get("revision") != run["revision"] or task.get("dubbing_generation_token") != run["token"]:
            raise DocumentConflict("Generation was superseded")
        return task

    def invalidate_generation(self, key, lang, run):
        task = self.generation_current(key, lang, run)
        self.publish(task, lang, {**self.state(task, lang), "run": None})

    def result(self, key, lang, context, *, require_current=False):
        task = self.task(key)
        view = self._view(task, lang, context)
        if require_current and (view["audio_status"] != "current" or not self.path(self.state(task, lang).get("audio_path")).is_file()):
            raise DocumentConflict("Current matching dubbed audio required")
        data = self.load(self.state(task, lang)["path"]) if context == "dubbing" else self.translation(task, lang)
        for row, overlay in zip(data["segments"], view["rows"]):
            row.update(start=overlay["start"], end=overlay["end"])
        return data

    def publish_render(self, key, lang, revision, audio_id, video, fields=None):
        task = self.task(key)
        state = self.state(task, lang)
        if state.get("revision") != revision or state.get("audio_id") != audio_id or self._view(task, lang, "dubbing")["audio_status"] != "current":
            raise DocumentConflict("Render was superseded")
        path = self.path(video)
        if not path.is_file():
            raise ValueError("Video unavailable")
        self.publish(task, lang, {**state, "video_path": str(path)}, fields=fields)

    def generation_status(self, key, lang, run, fields, *, invalidate=False):
        task = self.generation_current(key, lang, run)
        state = self.state(task, lang)
        return self.publish(task, lang, {**state, "run": None if invalidate else run}, fields=fields)

    def begin_render(self, key, lang):
        task = self.task(key)
        if self._view(task, lang, "dubbing")["audio_status"] != "current":
            raise DocumentConflict("Current matching dubbed audio required")
        state = self.state(task, lang)
        owner = dict(token=uuid4().hex, revision=state["revision"], audio_id=state["audio_id"],
                     generation=task.get("dubbing_generation_token"), raw_video_path=state.get("raw_video_path"))
        self.commit(task, {"render_owner": owner})
        return owner

    def render_status(self, key, lang, owner, fields, *, video=None):
        task = self.task(key)
        state = self.state(task, lang)
        if task.get("render_owner") != owner or task.get("dubbing_generation_token") != owner["generation"] or state.get("revision") != owner["revision"] or state.get("audio_id") != owner["audio_id"]:
            raise DocumentConflict("Render was superseded")
        if video:
            path = self.path(video)
            if not path.is_file():
                raise ValueError("Video unavailable")
            state = {**state, "video_path": str(path)}
        return self.publish(task, lang, state, fields=fields)
