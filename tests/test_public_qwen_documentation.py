import unittest
from pathlib import Path


class PublicQwenDocumentationTests(unittest.TestCase):
    def test_app_readmes_and_favicon_share_an_accessible_safe_logo(self):
        import xml.etree.ElementTree as ET

        root = Path(__file__).resolve().parents[1]
        asset = "subtitle-companion.svg"
        svg = ET.parse(root / "app/frontend/public" / asset).getroot()
        ns = {"svg": "http://www.w3.org/2000/svg"}
        self.assertEqual(svg.attrib["viewBox"], "0 0 64 64")
        self.assertEqual(svg.find("svg:title", ns).text, "Video Translator")
        self.assertTrue(svg.find("svg:desc", ns).text.strip())
        for element in svg.iter():
            self.assertNotIn(element.tag.rsplit("}", 1)[-1], ("script", "foreignObject", "image"))
            for key, value in element.attrib.items():
                self.assertFalse(key.lower().startswith("on"))
                if key.rsplit("}", 1)[-1] == "href":
                    self.assertTrue(value.startswith("#"))
        component = (root / "app/frontend/src/components/AppLogo.jsx").read_text(encoding="utf-8")
        self.assertIn(f'src="/{asset}"', component)
        self.assertIn('alt="Video Translator logo"', component)
        self.assertNotIn("<svg", component)
        for filename in ("README.md", "README.zh-CN.md", "app/frontend/index.html"):
            self.assertIn(asset, (root / filename).read_text(encoding="utf-8"))

    def test_readmes_cover_current_release_and_settings_routes(self):
        from app.core.settings_schema import SETTINGS_BY_KEY

        root = Path(__file__).resolve().parents[1]
        for filename in ("README.md", "README.zh-CN.md"):
            document = (root / filename).read_text(encoding="utf-8")
            self.assertIn("github.com/jacky0jia/video_translator/releases", document)
            self.assertIn("v0.1.0-alpha.6", document)
            self.assertIn("XLSX", document)
            self.assertIn("start-portable.bat", document)
            self.assertIn("install-upstream.bat", document)
            mode_line = next(line for line in document.splitlines() if "`TTS_MODE`" in line)
            for mode in SETTINGS_BY_KEY["TTS_MODE"].choices:
                self.assertIn(f"`{mode}`", mode_line)
            self.assertIn("RX 5700 XT", document)
            self.assertIn("Vulkan", document)
            self.assertIn("UI_LANGUAGE", document)
            self.assertIn("MIT", document)
            self.assertNotIn("edition", document.lower())
            self.assertNotIn("Supporter", document)
            self.assertNotIn("Standard", document)
            self.assertIn("API", document)
            self.assertIn("ASR small", document)
            self.assertNotIn("v0.1.0-alpha.0", document)
        english = (root / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("no Windows installer or portable release yet", english)
        self.assertIn("without per-minute cloud API fees", english)
        self.assertIn("does not automatically detect idle hardware", english)

    def test_readmes_describe_the_same_private_worker_boundary(self):
        root = Path(__file__).resolve().parents[1]
        english = (root / "README.md").read_text(encoding="utf-8")
        chinese = (root / "README.zh-CN.md").read_text(encoding="utf-8")

        for document in (english, chinese):
            self.assertIn("Qwen3-TTS-12Hz-1.7B-Base-GGUF", document)
            self.assertIn("LibriVox", document)
            self.assertIn("`qwen-tts`", document)
            self.assertIn("`llama-tts`", document)

        self.assertIn("private `llama-tts` worker", english)
        self.assertIn("私有 `llama-tts` worker", chinese)
        self.assertNotIn("until LM Studio exposes", english)
        self.assertIn("blocks LAN access", english)
        self.assertIn("cross-origin browser requests", english)
        self.assertIn("SECURITY.md", english)
        changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("## 0.1.0-alpha.2 - 2026-09-18", changelog)
        self.assertIn("## 0.1.0-alpha.3 - 2026-09-19", changelog)

    def test_frontend_release_version_matches_current_changelog(self):
        import json

        root = Path(__file__).resolve().parents[1]
        frontend = root / "app/frontend"
        manifest = json.loads((frontend / "package.json").read_text(encoding="utf-8"))
        lock = json.loads((frontend / "package-lock.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], "0.1.0-alpha.6")
        self.assertEqual(lock["version"], manifest["version"])
        self.assertEqual(lock["packages"][""]["version"], manifest["version"])
        self.assertIn("## " + manifest["version"] + " - 2026-12-28", (root / "CHANGELOG.md").read_text(encoding="utf-8"))

    def test_notices_record_model_and_voice_asset_redistribution_metadata(self):
        root = Path(__file__).resolve().parents[1]
        for filename in ("THIRD-PARTY-NOTICES.md", "THIRD-PARTY-NOTICES.zh-CN.md"):
            notice = (root / filename).read_text(encoding="utf-8")
            self.assertIn("Qwen3-TTS-12Hz-1.7B-Base-GGUF", notice)
            self.assertIn("LibriVox", notice)
            self.assertIn("SOURCES.json", notice)


if __name__ == "__main__":
    unittest.main()
