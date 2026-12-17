import json
import logging
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from app.core.config import settings
from app.core.output_paths import to_output_url
from app.services.dub_subtitle_alignment import corrected_result
from app.services.dubbing_documents import Documents, DocumentConflict
from uuid import uuid4
from app.core.history import history_manager
from app.core.events import emit_event, task_event_snapshot
from app.core.schemas import TranscriptionResult
from app.services.formatter_service import subtitle_formatter
from app.services.video_encoding import encode_args, select_encoder
from app.services.video_output import make_output_plan

logger = logging.getLogger(__name__)
END_NOTE_URL = "https://github.com/jacky0jia/video_translator"


class VideoBurnService:
    def __init__(self):
        self.ffmpeg_path = settings.ffmpeg_path

    def _load_transcription(self, path: str) -> Optional[TranscriptionResult]:
        try:
            p = Path(path)
            if not p.exists():
                return None
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            return TranscriptionResult(**data)
        except Exception as e:
            logger.error(f"Failed to load transcription from {path}: {e}")
            return None

    def _get_duration(self, result: Optional[TranscriptionResult]) -> float:
        if result and result.segments:
            return result.segments[-1].end
        return 0.0

    def _probe_video_profile(self, video_path: Path) -> Dict[str, Any]:
        """Record source parameters before subtitle burn requires a re-encode."""
        try:
            ffprobe_path = Path(self.ffmpeg_path).parent / "ffprobe.exe"
            if not ffprobe_path.exists():
                ffprobe_path = Path(self.ffmpeg_path).parent / "ffprobe"
            cmd = [
                str(ffprobe_path),
                "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=codec_name,width,height,bit_rate,avg_frame_rate,pix_fmt,color_space,color_transfer,color_primaries:stream_tags=BPS,BPS-eng:format=duration,bit_rate,size",
                "-of", "json",
                str(video_path),
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=30)
            data = json.loads(result.stdout)
            stream = data["streams"][0]
            bitrate = stream.get("bit_rate")
            duration = float((data.get("format") or {}).get("duration") or 0)
            bitrate_source = 'stream'
            if not str(bitrate or '').isdigit() or int(bitrate) <= 0:
                tags = stream.get('tags') or {}
                bitrate = tags.get('BPS') or tags.get('BPS-eng')
                bitrate_source = 'stream_tags'
            if not str(bitrate or '').isdigit() or int(bitrate) <= 0:
                # MKV often omits stream bit_rate. Container average includes
                # audio/overhead, so record it as an estimate, not exact video rate.
                container = data.get('format') or {}
                bitrate = container.get('bit_rate')
                if (not str(bitrate or '').isdigit() or int(bitrate) <= 0) and duration > 0:
                    bitrate = int(float(container.get('size') or video_path.stat().st_size) * 8 / duration)
                bitrate_source = 'container_estimate'
            profile = {
                "probed": True, "codec": str(stream.get("codec_name") or "unknown"),
                "width": int(stream["width"]), "height": int(stream["height"]),
                "duration": duration if duration > 0 else None,
                "bitrate": int(bitrate) if str(bitrate or "").isdigit() else None,
                "bitrate_source": bitrate_source,
                "frame_rate": str(stream.get("avg_frame_rate") or "unknown"),
                "pixel_format": str(stream.get("pix_fmt") or "unknown"),
                "color_space": str(stream.get("color_space") or "unknown"),
                "color_transfer": str(stream.get("color_transfer") or "unknown"),
                "color_primaries": str(stream.get("color_primaries") or "unknown"),
            }
            logger.info("Source video profile before subtitle burn: %s", profile)
            return profile
        except Exception as e:
            logger.warning("Failed to probe source video profile: %s", e)
            return {"probed": False, "codec": "unknown", "width": 1920, "height": 1080,
                    "duration": None, "bitrate": None, "frame_rate": "unknown", "pixel_format": "unknown",
                    "color_space": "unknown", "color_transfer": "unknown", "color_primaries": "unknown"}

    @staticmethod
    def _video_output_args(profile: Dict[str, Any]) -> list[str]:
        args = ["-fps_mode", "passthrough", "-pix_fmt", "yuv420p", "-map_metadata", "0"]
        for source_key, option in (("color_space", "-colorspace"),
                                   ("color_transfer", "-color_trc"),
                                   ("color_primaries", "-color_primaries")):
            value = profile.get(source_key)
            if value and value != "unknown":
                args.extend((option, str(value)))
        return args

    def _generate_ass(
        self,
        task: Dict[str, Any],
        show_source: bool,
        show_target: bool,
        style: Dict[str, Any],
        temp_dir: Path,
        target_lang: Optional[str] = None,
        playres_x: int = 1920,
        playres_y: int = 1080,
        end_note_enabled: bool = False,
        video_duration: float = 0,
        dubbed: bool = False,
    ) -> Tuple[Path, float]:
        logger.info(f"Generating ASS for task {task['task_id']}: show_source={show_source}, show_target={show_target}, target_lang={target_lang}")
        original_result = None
        result = None

        if show_source and task.get("transcription_path"):
            logger.info(f"Loading source subtitle from {task['transcription_path']}")
            original_result = self._load_transcription(task["transcription_path"])
            if original_result:
                logger.info(f"Source subtitle loaded: {len(original_result.segments)} segments")

        if show_target:
            trans_path = None
            if target_lang:
                trans_path = (task.get("transcription_path") if target_lang == "source"
                              else (task.get("translations") or {}).get(target_lang))
            else:
                trans_path = task.get("translation_path")
                if not trans_path and task.get("translations"):
                    trans_path = next(iter(task["translations"].values()))
            if trans_path:
                logger.info(f"Loading target subtitle from {trans_path}")
                result = self._load_transcription(trans_path)
                if result:
                    logger.info(f"Target subtitle loaded: {len(result.segments)} segments")

        if dubbed and (show_source or show_target):
            language = target_lang or task.get("dubbing_target_lang") or task.get("target_lang") or "source"
            data = Documents(history_manager, settings.OUTPUT_DIR).result(task["task_id"], language, "dubbing", require_current=True)
            result = TranscriptionResult(**data) if show_target else None
            if show_source:
                if all('source_text' in row for row in data['segments']):
                    original_result = TranscriptionResult(**{**data, 'segments': [{**row, 'text': row['source_text']} for row in data['segments']]})
                for original, row in zip(original_result.segments, data["segments"]):
                    original.start, original.end = row["start"], row["end"]

        if not result and not original_result and not end_note_enabled:
            raise ValueError("No subtitle data available for burn-in")

        if show_source and not original_result:
            raise ValueError("Source subtitle data not found")
        if show_target and not result:
            raise ValueError("Target subtitle data not found")

        ass_content = subtitle_formatter.to_ass(
            result=result or original_result or TranscriptionResult(video_source="", language="", segments=[]),
            original_result=original_result if show_source else None,
            source_color=style.get("sourceColor"),
            target_color=style.get("targetColor"),
            font_size=style.get("fontSize"),
            offset_y=style.get("offsetY"),
            show_source=show_source,
            show_target=show_target,
            playres_x=playres_x,
            playres_y=playres_y,
            bold=style.get("bold"),
            font_family=style.get("fontFamily"),
        )

        if end_note_enabled:
            if video_duration <= 0:
                raise ValueError("Video duration is required for the end note")
            ass_content = self._append_end_note(ass_content, video_duration, playres_x, playres_y, dubbed)

        ass_path = temp_dir / f"burn_{task['task_id']}.ass"
        with open(ass_path, "w", encoding="utf-8-sig") as f:
            f.write(ass_content)

        # Log first few lines of ASS for debugging subtitle width
        logger.info(f"ASS file generated at {ass_path}, first 15 lines:\n" + "\n".join(ass_content.splitlines()[:15]))

        duration = max(video_duration, self._get_duration(original_result), self._get_duration(result))
        return ass_path, duration

    @staticmethod
    def _append_end_note(content: str, duration: float, width: int, height: int, dubbed: bool) -> str:
        """Overlay a visual-only credit during the existing final three seconds."""
        font_size = max(12, min(30, round(width * 0.0125)))
        margin = max(12, round(width * 0.03))
        top = max(12, round(height * 0.04))
        start = subtitle_formatter._format_timestamp(max(0, duration - 3), "ass")
        end = subtitle_formatter._format_timestamp(duration, "ass")
        description = "AI-assisted translation and dubbing with Video Translator" if dubbed else "AI-assisted translation with Video Translator"
        style = (
            f"Style: EndNote,Arial,{font_size},&H00FFFFFF,&H00000000,&H00000000,&H60000000,"
            f"0,0,0,0,100,100,0,0,3,6,0,9,{margin},{margin},{top},1"
        )
        event = (
            f"Dialogue: 1,{start},{end},EndNote,,0,0,0,,"
            f"{{\\an9\\pos({width - margin},{top})}}{description}\\N{END_NOTE_URL}"
        )
        return content.replace("\n[Events]", f"\n{style}\n\n[Events]", 1) + "\n" + event

    def _parse_time(self, time_str: str) -> float:
        parts = time_str.split(":")
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        elif len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
        return float(parts[0])

    def _to_download_url(self, file_path: Path) -> str:
        return to_output_url(file_path)

    def burn(
        self,
        task_id: str,
        show_source: bool,
        show_target: bool,
        style: Dict[str, Any],
        target_lang: Optional[str] = None,
        video_path_override: Optional[str] = None,
        output_field: str = "burn_path",
        end_note_enabled: bool = False,
        output_options: Optional[dict] = None,
    ) -> str:
        if output_field not in {"burn_path", "dubbing_video_path"}:
            raise ValueError("Unsupported burn output field")

        task = history_manager.get_task(task_id)
        if not task:
            raise ValueError("Task not found")

        documents = Documents(history_manager, settings.OUTPUT_DIR)
        language = target_lang or task.get("dubbing_target_lang") or task.get("target_lang") or "source"
        run = None
        if output_field == "dubbing_video_path":
            documents.result(task_id, language, "dubbing", require_current=True)
            run = documents.begin_render(task_id, language)
            bound_video = run.get("raw_video_path")
            if not bound_video or (video_path_override and Path(video_path_override).resolve() != Path(bound_video).resolve()):
                raise DocumentConflict("Render video does not match captured audio")
            video_path_override = bound_video
        def publish_fields(fields):
            if run:
                return documents.render_status(task_id, language, run, fields)
            else:
                return history_manager.update_task(task_id, fields)
        def publish_video(url, profile):
            fields = {"burn_status": "completed", output_field: url, "output_video_profile": profile}
            if run:
                # Register the file FFmpeg wrote, not its once-encoded browser URL.
                documents.render_status(task_id, language, run, fields, video=output_path)
            else:
                history_manager.update_task(task_id, fields)
        video_path = video_path_override or task.get("upload_path") or task.get("source_path")
        if not video_path:
            raise ValueError("Source video path not found")

        video_path_obj = Path(video_path)
        if output_field == "dubbing_video_path" and to_output_url(video_path_obj) != task.get("dubbing_raw_video_path"):
            task = {**task, "dub_subtitle_alignment": None}
        if not video_path_obj.exists():
            raise ValueError("Source video file not found")

        temp_dir = Path(settings.TEMP_DIR)
        temp_dir.mkdir(parents=True, exist_ok=True)

        ass_path: Optional[Path] = None
        lang_display = target_lang or task.get("target_lang") or ""
        try:
            profile_path = video_path_obj
            if output_options is not None and output_field == 'dubbing_video_path':
                original = Path(task.get('upload_path') or task.get('source_path') or '')
                if original.is_file():
                    profile_path = original
            source_profile = self._probe_video_profile(profile_path)
            publish_fields({"source_video_profile": source_profile})
            plan = (make_output_plan(self.ffmpeg_path, source_profile, output_options)
                    if output_options is not None else select_encoder(self.ffmpeg_path, source_profile))
            video_width, video_height = plan.get('width', source_profile['width']), plan.get('height', source_profile['height'])
            ass_path, duration = self._generate_ass(
                task, show_source, show_target, style, temp_dir, target_lang, video_width, video_height,
                end_note_enabled, source_profile.get("duration") or 0, output_field == "dubbing_video_path",
            )

            stem = Path(task["filename"]).stem
            ts = uuid4().hex
            suffix = ("dubbed_subtitled" if show_source or show_target else "dubbed_endnote") if output_field == "dubbing_video_path" else "burned"
            output_name = f"{stem}_{suffix}_{ts}.mp4"
            output_path = settings.OUTPUT_DIR / output_name
            settings.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            encoding_args = encode_args(plan['encoder'], plan['bitrate'])
            publish_fields({'video_encoding': plan})
            def encoding_event(progress):
                event = {'status': 'burning', 'message': 'software_encoding' if plan['software'] else 'source_codec_encoding',
                        'video_codec': plan['codec'].upper(), 'video_encoder': plan['encoder'],
                        'target_lang': lang_display, 'progress': progress}
                saved = publish_fields({**event, 'progress_percent': progress})
                return {**(task_event_snapshot(saved) if isinstance(saved, dict) else {}), **event}
            output_args = self._video_output_args(source_profile)
            def video_filter():
                scale = (f"scale={video_width}:{video_height}," if
                         (video_width, video_height) != (source_profile['width'], source_profile['height']) else '')
                return scale + f"subtitles={ass_path.name}:wrap_unicode=1"
            logger.info(
                "Burn quality: source=%s encoder=%s args=%s",
                source_profile,
                plan['encoder'],
                encoding_args,
            )
            cmd = [
                self.ffmpeg_path, "-y", "-nostats", "-progress", "pipe:2", "-i", str(video_path_obj),
                "-vf", video_filter(),
                *encoding_args,
                *output_args,
                "-c:a", "copy",
                str(output_path),
            ]

            logger.info(f"Starting burn for task {task_id}: {' '.join(cmd)}")

            publish_fields({"burn_status": "processing"})
            emit_event(task_id, encoding_event(0))

            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(temp_dir),
            )

            stderr_lines = []

            def read_stderr():
                last_progress = 0
                for line in iter(process.stderr.readline, b""):
                    stderr_lines.append(line)
                    line_str = line.decode("utf-8", errors="replace")
                    match = re.search(r"time=(\d+:\d+:\d+\.\d+)", line_str)
                    if match and duration > 0:
                        current_time = self._parse_time(match.group(1))
                        progress = min(int((current_time / duration) * 100), 99)
                        if progress > last_progress:
                            last_progress = progress
                            emit_event(task_id, encoding_event(progress))

            stderr_thread = threading.Thread(target=read_stderr, daemon=True)
            stderr_thread.start()
            process.wait()
            stderr_thread.join(timeout=2)

            if process.returncode != 0:
                err = b"".join(stderr_lines).decode("utf-8", errors="replace")[-500:] if stderr_lines else "Unknown FFmpeg error"
                # Hardware can fail after preflight. Legacy/source-codec/custom
                # routes retain their codec; balanced routes may use alternatives.
                if not plan['software']:
                    logger.warning('GPU encoder %s failed; replanning within the chosen output strategy: %s', plan['encoder'], err)
                    if output_options is None:
                        plan = select_encoder(self.ffmpeg_path, source_profile, software_only=True)
                    else:
                        plan = make_output_plan(self.ffmpeg_path, source_profile, output_options,
                                                excluded_encoders=(plan['encoder'],))
                        video_width, video_height = plan['width'], plan['height']
                        ass_path, duration = self._generate_ass(
                            task, show_source, show_target, style, temp_dir, target_lang, video_width, video_height,
                            end_note_enabled, source_profile.get('duration') or 0, output_field == 'dubbing_video_path',
                        )
                    publish_fields({'video_encoding': plan})
                    emit_event(task_id, encoding_event(0))
                    cmd = [
                        self.ffmpeg_path, "-y", "-nostats", "-progress", "pipe:2", "-i", str(video_path_obj),
                        "-vf", video_filter(),
                        *encode_args(plan['encoder'], plan['bitrate']),
                        *output_args,
                        "-c:a", "copy",
                        str(output_path),
                    ]
                    logger.info(f"Retrying burn with software encoder for task {task_id}: {' '.join(cmd)}")
                    process = subprocess.Popen(
                        cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        cwd=str(temp_dir),
                    )
                    stderr_lines = []
                    stderr_thread = threading.Thread(target=read_stderr, daemon=True)
                    stderr_thread.start()
                    process.wait()
                    stderr_thread.join(timeout=2)
                    if process.returncode == 0:
                        output_profile = self._probe_video_profile(output_path)
                        if source_profile["probed"] and output_profile["probed"] and (output_profile["width"], output_profile["height"]) != (video_width, video_height):
                            raise RuntimeError("Rendered video resolution differs from the source")
                        download_url = self._to_download_url(output_path)
                        publish_video(download_url, output_profile)
                        emit_event(task_id, {"status": "burning_completed", "message": "completed", "target_lang": lang_display, "progress": 100})
                        logger.info(f"Burn completed (fallback) for task {task_id}: {output_path}")
                        return download_url
                logger.error(f"FFmpeg burn failed: {err}")
                publish_fields({"burn_status": "failed", "burn_error": err})
                emit_event(task_id, {"status": "burning_failed", "message": "failed", "target_lang": lang_display, "progress": 0})
                raise RuntimeError(f"FFmpeg burn failed: {err}")

            output_profile = self._probe_video_profile(output_path)
            if source_profile["probed"] and output_profile["probed"] and (output_profile["width"], output_profile["height"]) != (video_width, video_height):
                raise RuntimeError("Rendered video resolution differs from the source")
            download_url = self._to_download_url(output_path)
            publish_video(download_url, output_profile)
            emit_event(task_id, {"status": "burning_completed", "message": "completed", "target_lang": lang_display, "progress": 100})
            logger.info(f"Burn completed for task {task_id}: {output_path}")
            return download_url

        except DocumentConflict:
            raise
        except Exception as e:
            logger.exception(f"Burn failed for task {task_id}")
            publish_fields({"burn_status": "failed", "burn_error": str(e)})
            emit_event(task_id, {"status": "burning_failed", "message": "failed", "target_lang": lang_display, "progress": 0})
            raise
        finally:
            # Keep ASS file for debugging; clean up manually if needed
            pass


video_burn_service = VideoBurnService()
