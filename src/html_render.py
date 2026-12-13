"""Render a local HTML artifact to a PNG screenshot.

Skills such as ``html-artifacts`` write a self-contained ``.html`` file and
expect a browser to show it. On QQ there is no browser, so the agent delivers a
picture instead: this module drives headless Chromium (Playwright) to capture
the page.

The Playwright *sync* API refuses to run inside a live asyncio loop, and tool
handlers may be invoked while one is running. Every render therefore happens in
its own short-lived thread with a private event loop.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import asyncio
import threading
from pathlib import Path
from typing import Any, Dict

from .logger import get_logger

log = get_logger("html_render")

HTML_SUFFIXES = {".html", ".htm"}

#: Chromium flags that keep headless launches working in containers / as root.
_CHROMIUM_ARGS = ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]


def is_html_file(path: Any) -> bool:
    """True when ``path`` looks like an HTML document (by suffix)."""
    try:
        return Path(str(path)).suffix.lower() in HTML_SUFFIXES
    except Exception:  # pragma: no cover - defensive
        return False


def _crop_png(path: Path, height: int) -> None:
    """Trim a screenshot to ``height`` pixels (best effort).

    Playwright's ``clip`` is clamped to the viewport, and ``full_page`` always
    paints at least one viewport of blank space below a short page, so the
    captured image is cropped afterwards.
    """
    try:
        from PIL import Image

        with Image.open(path) as image:
            if image.height <= height:
                return
            image.crop((0, 0, image.width, int(height))).save(path, "PNG")
    except Exception as exc:  # pragma: no cover - cosmetic only
        log.debug(_i18n_t("html_render_f8907437c6", "截图裁切失败（忽略）: %s"), exc)


async def _capture(
    source: Path,
    out_path: Path,
    *,
    width: int,
    full_page: bool,
    timeout: float,
    wait_ms: int,
    max_height: int,
    scale: int,
) -> None:
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(args=_CHROMIUM_ARGS)
        try:
            page = await browser.new_page(
                viewport={"width": max(320, int(width)), "height": 900},
                device_scale_factor=max(1, int(scale)),
            )
            await page.goto(
                source.resolve().as_uri(),
                wait_until="load",
                timeout=int(max(1.0, timeout) * 1000),
            )
            if wait_ms:
                # Let scripts / animations paint the first frame.
                await page.wait_for_timeout(int(wait_ms))

            metrics: Dict[str, int] = {}
            try:
                metrics = dict(await page.evaluate(
                    """() => {
                        const html = document.documentElement;
                        const body = document.body;
                        const content = Math.max(
                            html.getBoundingClientRect().height,
                            body ? body.scrollHeight : 0
                        );
                        const full = Math.max(
                            html.scrollHeight,
                            body ? body.scrollHeight : 0
                        );
                        return {content: Math.ceil(content), full: Math.ceil(full)};
                    }"""
                ) or {})
            except Exception:  # pragma: no cover - page may be exotic
                metrics = {}
            content_height = int(metrics.get("content") or 0)
            height = int(metrics.get("full") or 0)

            options: Dict[str, Any] = {
                "path": str(out_path),
                "type": "png",
                "full_page": bool(full_page),
            }
            await page.screenshot(**options)

            if full_page:
                target = content_height or height
                if max_height:
                    target = min(target, int(max_height))
                if target:
                    _crop_png(out_path, max(160, target))
        finally:
            await browser.close()


def render_html_screenshot(
    html_path: Any,
    out_path: Any,
    *,
    width: int = 1280,
    full_page: bool = True,
    timeout: float = 30.0,
    wait_ms: int = 500,
    max_height: int = 20000,
    scale: int = 1,
) -> Path:
    """Screenshot ``html_path`` into ``out_path`` (PNG) and return the path.

    Raises ``FileNotFoundError`` for a missing source and ``RuntimeError`` /
    ``TimeoutError`` when the render fails.
    """
    source = Path(html_path)
    if not source.is_file():
        raise FileNotFoundError(str(source))
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    failure: Dict[str, BaseException] = {}

    def _runner() -> None:
        try:
            asyncio.run(_capture(
                source,
                target,
                width=width,
                full_page=full_page,
                timeout=timeout,
                wait_ms=wait_ms,
                max_height=max_height,
                scale=scale,
            ))
        except BaseException as exc:  # noqa: BLE001 - re-raised in caller
            failure["error"] = exc

    thread = threading.Thread(target=_runner, name="html-screenshot", daemon=True)
    thread.start()
    thread.join(timeout + 30.0)
    if thread.is_alive():
        raise TimeoutError(_i18n_t("html_render_152d395a57", "渲染 {0} 超时", (source.name)))
    if "error" in failure:
        exc = failure["error"]
        if isinstance(exc, BaseException) and not isinstance(exc, Exception):
            raise exc
        raise RuntimeError(str(exc)) from exc
    if not target.is_file() or target.stat().st_size == 0:
        raise RuntimeError(_i18n_t("html_render_6807359095", "未生成截图"))
    return target


def default_screenshot_path(html_path: Any, out_dir: Any) -> Path:
    """A stable cache path for the screenshot of ``html_path``."""
    source = Path(html_path)
    import hashlib

    digest = hashlib.sha1(str(source.resolve()).encode("utf-8")).hexdigest()[:10]
    stem = source.stem or "artifact"
    return Path(out_dir) / f"{stem}-{digest}.png"


__all__ = [
    "HTML_SUFFIXES",
    "is_html_file",
    "render_html_screenshot",
    "default_screenshot_path",
]
