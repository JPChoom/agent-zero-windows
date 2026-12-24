"""Text from tools, models and scanned code must not become live HTML in the web UI."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# every expression bound with x-html, and why it is safe to insert
SAFE_X_HTML = {
    "$store.notificationStore.safeHtml(toast.message)": "sanitized",
    "$store.notificationStore.safeHtml(notification.message)": "sanitized",
    "$store.notificationStore.safeHtml(notification.detail)": "sanitized",
    "$store.notificationStore.getNotificationIcon(toast.type)": "fixed icon names",
    "$store.notificationStore?.getNotificationIcon(notification.type) || ''": "fixed icon names",
    "$store.welcomeStore.safeHtml(banner.html)": "sanitized",
    "$store.welcomeStore.safeHtml($store.welcomeStore.systemResourceBanner?.html)": "sanitized",
    "$store.mcpServersStore.renderedScanOutput": "renderSafeMarkdown",
    "$store.skillsScanStore.renderedScanOutput": "renderSafeMarkdown",
    "$store.pluginScan.renderedOutput": "renderSafeMarkdown",
    "$store.pluginValidator.renderedOutput": "renderSafeMarkdown",
    "$store.pluginListStore.readmeContent": "renderSafeMarkdown",
    "$store.pluginInstallStore.readmeContent": "renderSafeMarkdown",
    "$store.markdownModal.renderedHtml": "renderSafeMarkdown",
    "$store.editor.previewHtml()": "renderSafeMarkdown",
    "$store.chatInput.progressPlaceholderHtml": "escaped",
    "$store.folderPicker.entriesHtml": "escaped",
    "context.settingsComponentHtml": "an installed plugin's own page",
}


def _sources(*suffixes):
    for top in ("webui", "plugins"):
        for path in (ROOT / top).rglob("*"):
            if path.suffix in suffixes and "vendor" not in path.parts and ".min." not in path.name:
                yield path


def test_every_x_html_binding_is_known_to_be_safe():
    unknown = []
    for path in _sources(".html"):
        for found in re.findall(r'x-html="([^"]*)"', path.read_text(encoding="utf-8")):
            if found not in SAFE_X_HTML:
                unknown.append(f"{path.relative_to(ROOT)}: {found}")
    assert not unknown, unknown


def test_markdown_is_rendered_only_where_it_is_sanitized():
    allowed = {"safe-markdown.js", "messages.js"}
    offenders = [
        str(path.relative_to(ROOT))
        for path in _sources(".js", ".html")
        if path.name not in allowed
        and not path.name.startswith("transformers")
        and re.search(r"\bmarked(\.parse)?\(", path.read_text(encoding="utf-8", errors="replace"))
    ]
    assert not offenders, offenders
