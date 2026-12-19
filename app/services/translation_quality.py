"""Conservative script checks for Chinese translations, independent of alignment."""
import re

# Keep Latin product names, Greek symbols, math and punctuation intact.
_FOREIGN = re.compile(r"[\u0400-\u052f]+|[\u3041-\u3096\u30a1-\u30fa]+|[\uac00-\ud7a3]+|[\u0620-\u064a]+|[\u0904-\u0939]+")
_CHINESE = re.compile(r"[\u3400-\u9fff]")


def suspicious_translation(source, text, language):
    if (language or "").lower().replace("_", "-").split("-")[0] not in {
        "chinese", "zh", "中文", "简体中文", "繁體中文"
    }:
        return False
    source = source or ""
    if "\ufffd" in text and "\ufffd" not in source:
        return True
    if not _CHINESE.search(text):
        return False
    original = {word.casefold() for word in _FOREIGN.findall(source)}
    return any(word.casefold() not in original for word in _FOREIGN.findall(text))
