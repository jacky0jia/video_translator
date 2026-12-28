# Changelog

## Unreleased

## 0.1.0-alpha.6 - 2026-12-28

- Edit translated subtitles and dubbing scripts independently. Export bilingual XLSX, JSON or SRT review copies and preview changes before importing.
- Check Chinese translations for unexpected characters, identify suspicious transcription fragments and protect deliberate edits.
- Recover short dubbing delays before requesting shorter translations. Reject prolonged Qwen boundary noise and retry affected speech.
- Group shared source text in the script editor and keep review links visible with compact notices.

- Use a fixed 30-second context with word timestamps for local speech recognition, then split recognized output into display subtitles using the configurable subtitle segment duration.
- Serialize in-process history transactions across managers and atomically replace saved history; preserve unreadable or invalid records instead of silently replacing them with empty history.
- Recover interrupted rendering pipelines as failed rather than leaving phantom running states after restart; classify TTS/translation model preparation by stage rather than displaying it as transcription.

- Keep segmented progress and completion scoped to the selected workflow; switching from completed subtitles to unrun dubbing no longer marks dubbing/rendering complete.

- Retry local ASR once on non-finite scores or pathological symbol repetition; fail explicitly if recovery still produces invalid output.
- Read legacy null ASR confidence safely and preserve deliberately cleared subtitle rows without asking translation models to invent speech or shifting row numbers.

- Add a collapsible Dubbing “Output video” section with real source metadata, capability-tested output plans, estimated size, and automatic-balanced / original-resolution / original-codec / custom choices.
- Default AV1 hardware fallback to bounded-bitrate HEVC/H.264 at up to 1440p, retaining aspect ratio and frame timing. Keep source codec/resolution as an explicit choice, and preserve the original video stream when no visual overlays are requested.
- Save output choices per task and through compression approval; scale subtitle layout to the selected output resolution.

- Preserve the source video codec when burning subtitles or the end note (AV1, HEVC, H.264, VP9 and MPEG-4), rather than unconditionally converting to high-bitrate H.264.
- Use source video bitrate, MKV stream bitrate tags, or an explicitly marked container-average estimate as a VBR size target. Retain original frame timing and resolution; re-encoding is not lossless and final size may vary.
- Verify hardware encoder usability before rendering and replan hardware failures within the selected output strategy. Show localized CPU-rendering progress and clearly report missing encoders; source-codec and custom choices never silently switch codecs.

## 0.1.0-alpha.5 - 2026-10-06

- Exclude Conda installation metadata/history and pip direct-install provenance from the portable Python runtime; these are not needed to run the application and can contain developer-local paths.
- Gate public builds and independent bundle verification on personal-path and installation/session metadata checks, without removing third-party attribution or exposing matching private values in logs.
- Privacy packaging correction only; translation, dubbing and hardware support are unchanged from alpha.4.

## 0.1.0-alpha.4 - 2026-10-06

- Preserve edited translations when starting dubbing and reliably refresh task completion and stage progress.
- Add subtitle alignment/overlap review warnings, editable timing, and source-scaled subtitle positioning for more consistent previews and rendered output.
- Use concise, faithful initial translations; require explicit approval before shortening measured overlong dubbing text, with matching subtitles and speech.
- Reuse verified unchanged utterance audio after translation edits or approved compression, while rebuilding the complete timeline and video.
- Inspect media duration through WAV headers or container metadata instead of decoding entire videos before dubbing.
- Add a default-on, optional visual AI credit/GitHub end note without narration.
- Refresh responsive settings/workflow UI, localized progress messages, and stage/detail progress hierarchy.
- Improve local browser authorization while retaining the local-only security boundary.

## 0.1.0-alpha.3 - 2026-09-19

- Preview exported subtitle text, dubbing audio and generated video from the task's Export panel, with bounded subtitle reads and clear missing-file feedback.
- Remove the personal author name from the application's About panel while retaining license and contributor notices.
- Refresh the application logo and favicon with the same accessible mark used in the READMEs.

## 0.1.0-alpha.2 - 2026-09-18

- Harden the local-only HTTP boundary against cross-origin requests and unexpected hosts.
- Ignore proxy headers in launchers, isolate uploaded/generated content and limit request bodies.
- Keep original media display names while storing uploads under unique names.
- Restrict translation files to application outputs and validate filename components.
- Fix video suffix ranges and reject invalid seek ranges.
- Update vulnerable frontend build dependencies and block old pip/wheel in new public builds.
- Clarify deployment, privacy and update boundaries in the English security policy.

## 0.1.0-alpha.1 - 2026-09-17

- Publish the Windows x64 public core with user-installed upstream dependencies.
- Add the English setup menu, pinned source verification and Qwen transactional installation.
- Preserve the saved local interface language after browser and application restart.
- Include accepted Qwen CUDA/CPU routes, Edge Chinese/English/Japanese/Korean and the RX 5700 XT Qwen Vulkan route.

## 0.1.0-alpha.0 - 2026-08-16

- 公开首个源码测试版，默认翻译路线迁移到 LM Studio。
- 完成 Windows 干净环境安装、80 项后端测试和前端生产构建验证。
- 使用 15 分钟真实视频验证转写、翻译、字幕、配音、取消、重试和资源释放。
- 重构处理面板并补充桌面与移动端浏览器回归。
- 增加公开安装文档、示例配置、MIT License、贡献与安全说明和 GitHub Actions CI。

## 2026-08-11

- 完成项目级单 GPU FIFO 编排与阶段租约。
- 将 faster-whisper 放入独立 worker，阶段结束后可靠释放 CUDA/CTranslate2 显存。
- 接入 Ollama 原生模型预加载、驻留确认和显式卸载。
- 新增完整处理流水线及统一进度、取消、失败和恢复状态。
- 本地 Kokoro 模型资产迁移到仓库级 `models/kokoro/`。
- 韩语自动路由到 Edge TTS，并增加在线服务隐私与断网提示。
- 修复日语 G2P、510 音素越界和配音文本时长适配问题。
- 修复跨语言复用旧 WAV/MP4 的断点续跑问题。
- 默认应用端口由 Windows 保留范围内的 `8080` 调整为 `8769`。
- 中文、日语、韩语等多语言完整流水线通过自动化与 UI 人工验收。

## 2026-06-18

- 实现字幕烧录到视频功能。
- 完善双语字幕预览、编辑、样式控制、导出和移动端体验。
- 修复路径遍历、命令注入、SSRF 等安全问题。

## 2026-06-15

- 为 ASR 模型和 FFmpeg 路径添加浏览按钮。
- 重构设置面板。

## 2026-06-14

- 修复转录文件冲突问题。
- 添加导出文件名对话框。
