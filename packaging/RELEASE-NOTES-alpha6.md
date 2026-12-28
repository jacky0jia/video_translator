# Video Translator v0.1.0-alpha.6

Windows x64 portable core · Alpha prerelease

## Changes

- Edit subtitles and dubbing scripts separately. In Bilingual review, export XLSX, JSON or bilingual SRT. Edit column F in Excel or revision in JSON. For SRT, keep the filename and edit only the translation. Preview the changes before applying them. Undo is available until you leave or edit that document.
- Review unexpected characters in Chinese translations and suspected recognition artifacts. Shared source passages now appear once across the matching dubbing rows.
- Dubbing can recover brief delays during continuous narration. Qwen retries speech with prolonged leading or trailing noise. Regenerate dubbing after editing a script.

## Installation

Verify VideoTranslator-v0.1.0-alpha.6-win-x64.zip against SHA256SUMS.txt. Extract to a fresh directory and keep the old installation and task history for rollback. Read README-PORTABLE.md and run start-portable.bat. Use install-upstream.bat to install FFmpeg, Kokoro and Qwen dependencies as needed. Configure LM Studio and translation models separately.

This package includes the Python runtime, frontend, ASR small and eight reference voices. Performance and output quality depend on the local hardware and models. Review generated subtitles and speech before distributing a video.
