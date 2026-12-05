"""教材 OCR Provider 的发现、选择与 MinerU 本地/云端适配。

OCR 只负责把页面还原为 Markdown、LaTeX 和图片资源，不负责判断题型或生成答案。
``auto`` 模式优先本地 MinerU 或 MinerU Precision API，均不可用时由上层回退到 pypdf 文字层。
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pypdf import PdfReader

from infrastructure.runtime import selection_store
from infrastructure.runtime.contracts import (
    RuntimeConfigSnapshot,
    attach_runtime_config,
)

OcrProvider = Literal["auto", "mineru", "pypdf"]


@dataclass
class OcrSelection:
    provider: OcrProvider = "mineru"


class OcrRuntime:
    """保存进程级 OCR 选择，并隔离 MinerU 命令行细节。"""

    def __init__(self) -> None:
        stored = (selection_store.load("ocr") or {}).get("provider", "")
        configured = stored or os.getenv("OCR_PROVIDER", "mineru").strip().lower()
        self._selection = OcrSelection(
            provider=configured if configured in {"auto", "mineru", "pypdf"} else "mineru"  # type: ignore[arg-type]
        )
        self._selection_override: ContextVar[OcrSelection | None] = ContextVar(
            "ocr_selection_override", default=None,
        )

    @property
    def selection(self) -> OcrSelection:
        """Return a task-pinned OCR provider or the process default."""
        return self._selection_override.get() or self._selection

    @selection.setter
    def selection(self, value: OcrSelection) -> None:
        self._selection = value

    @contextmanager
    def use_selection(self, provider: str):
        """Pin OCR selection for one queued task without changing process state."""
        token = self._selection_override.set(OcrSelection(provider))  # type: ignore[arg-type]
        try:
            yield
        finally:
            self._selection_override.reset(token)

    def mineru_command(self) -> Path | None:
        """按显式配置、项目虚拟环境、PATH 的顺序寻找 MinerU。"""
        configured = os.getenv("MINERU_COMMAND", "").strip()
        project_root = Path(__file__).resolve().parents[3]
        which_mineru = shutil.which("mineru")
        candidates = [
            Path(configured).expanduser() if configured else None,
            project_root / ".mineru-venv" / "bin" / "mineru",
            Path("/opt/mineru/bin/mineru"),
            Path(which_mineru) if which_mineru else None,
        ]
        return next(
            (path for path in candidates if path and path.is_file() and os.access(path, os.X_OK)),
            None,
        )

    def mineru_api_url(self) -> str:
        """Return the MinerU cloud API origin without exposing credentials."""
        return os.getenv("MINERU_API_URL", "https://mineru.net").strip().rstrip("/")

    def mineru_api_key(self) -> str:
        """Read the cloud token only at request time so it never enters runtime state."""
        return os.getenv("MINERU_API_KEY", "").strip()

    def mineru_api_available(self) -> bool:
        return bool(self.mineru_api_key())

    def catalog(self) -> dict:
        command = self.mineru_command()
        api_available = self.mineru_api_available()
        mineru_available = bool(command or api_available)
        effective = self.selection.provider
        if effective == "auto":
            effective = "mineru" if mineru_available else "pypdf"
        elif effective == "mineru" and not mineru_available:
            effective = "pypdf"
        in_container = os.getenv("DOTTY_RUNTIME_MODE") == "docker" or Path("/.dockerenv").is_file()
        if command:
            mineru_detail = str(command)
        elif api_available:
            mineru_detail = f"云端 API：{self.mineru_api_url()}"
        else:
            mineru_detail = (
                "Docker API 未挂载 MinerU；请配置 MINERU_API_URL/MINERU_API_KEY，或使用本机后端"
                if in_container
                else "未安装：需要本地 Python 3.12 环境和模型，或配置 MinerU 云 API"
            )
        return {
            "selected": self.selection.provider,
            "effective": effective,
            "providers": [
                {"id": "auto", "label": "自动选择", "available": True, "detail": "优先 MinerU；不可用时仅抽取 PDF 文字层"},
                {"id": "mineru", "label": "MinerU OCR", "available": mineru_available, "detail": mineru_detail},
                {"id": "pypdf", "label": "PDF 文字层", "available": True, "detail": "速度快，但不能识别纯扫描图片"},
            ],
        }

    def select(self, provider: OcrProvider) -> dict:
        if provider == "mineru" and not (self.mineru_command() or self.mineru_api_available()):
            raise ValueError("MinerU 尚未安装或配置云 API")
        self.selection.provider = provider
        selection_store.save("ocr", {"provider": provider})
        return self.catalog()

    def should_use_mineru(self) -> bool:
        return bool(self.mineru_command() or self.mineru_api_available()) and self.selection.provider in ("auto", "mineru")

    def config_snapshot(
        self, *, provider: str | None = None, runtime_name: str = "ocr", timeout: float = 900.0,
    ) -> RuntimeConfigSnapshot:
        """Return provider/fallback configuration without exposing local paths."""
        return RuntimeConfigSnapshot(
            provider=provider or self.selection.provider,
            model=None,
            runtime=runtime_name,
            schema="ocr-markdown-v1",
            prompt="ocr-pipeline",
            timeout=timeout,
        )

    def page_count(self, source_path: Path) -> int:
        """优先进程内读取页数；仅在 pypdf 无法解析受损 PDF 时回退到 MinerU PDFium 子进程。"""
        try:
            return len(PdfReader(str(source_path)).pages)
        except Exception:
            command = self.mineru_command()
            if command is None and self.mineru_api_available():
                raise
            interpreter = command.parent / "python" if command else None
            if not interpreter or not interpreter.is_file():
                raise RuntimeError("MinerU Python 环境不可用")
            completed = subprocess.run(
                [
                    str(interpreter),
                    "-c",
                    "import pypdfium2,sys; print(len(pypdfium2.PdfDocument(sys.argv[1])))",
                    str(source_path),
                ],
                capture_output=True, text=True, timeout=30, check=False,
            )
            if completed.returncode != 0:
                detail = completed.stderr.strip() or completed.stdout.strip()
                raise RuntimeError(f"PDFium 读取页数失败：{detail[-500:]}")
            return int(completed.stdout.strip())

    @staticmethod
    def _persist_structured_output(output_dir: Path, asset_dir: Path) -> None:
        """保留 MinerU 可选的结构化 JSON（*_content_list.json / *_middle.json / layout.json）。"""
        for pattern, target_name in (
            ("*_content_list.json", "source.content_list.json"),
            ("*_middle.json", "source.middle.json"),
            ("layout.json", "source.middle.json"),
        ):
            candidates = sorted(output_dir.rglob(pattern), key=lambda p: p.stat().st_size, reverse=True)
            destination = asset_dir / target_name
            if candidates and not destination.exists():
                shutil.copy2(candidates[0], destination)

    @staticmethod
    def _page_range(start_page: int, end_page: int | None) -> str | None:
        return f"{start_page + 1}-{end_page + 1}" if end_page is not None else None

    def _cloud_json(self, path: str, *, method: str = "GET", payload: dict | None = None) -> dict:
        """Call MinerU's JSON API while keeping signed URLs and tokens out of errors."""
        token = self.mineru_api_key()
        if not token:
            raise RuntimeError("未配置 MINERU_API_KEY")
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            f"{self.mineru_api_url()}{path}",
            data=body,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
            },
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                result = json.load(response)
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"MinerU 云 API 请求失败（HTTP {error.code}）") from error
        except (OSError, ValueError, urllib.error.URLError) as error:
            raise RuntimeError(f"MinerU 云 API 不可用：{type(error).__name__}") from error
        if not isinstance(result, dict) or result.get("code") not in (None, 0):
            message = result.get("msg", "未知错误") if isinstance(result, dict) else "返回格式错误"
            raise RuntimeError(f"MinerU 云 API 返回错误：{str(message)[:240]}")
        return result

    @staticmethod
    def _extract_zip(zip_bytes: bytes, output_dir: Path) -> None:
        """Extract a remote result archive without allowing path traversal."""
        root = output_dir.resolve()
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
            for member in archive.infolist():
                target = (root / member.filename).resolve()
                if not target.is_relative_to(root):
                    raise RuntimeError("MinerU 结果压缩包包含非法路径")
                if member.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(member))

    def _collect_mineru_output(
        self,
        output_dir: Path,
        *,
        mode: str,
        start_page: int,
        end_page: int | None,
        asset_dir: Path | None,
        asset_url_prefix: str,
        prefer_full_md: bool = False,
        missing_error: str = "MinerU 没有生成 Markdown",
    ) -> tuple[str, dict]:
        markdown_files = (
            sorted(output_dir.rglob("full.md"), key=lambda p: p.stat().st_size, reverse=True)
            if prefer_full_md
            else []
        ) or sorted(output_dir.rglob("*.md"), key=lambda p: p.stat().st_size, reverse=True)
        if not markdown_files:
            raise RuntimeError(missing_error)
        markdown = markdown_files[0].read_text(encoding="utf-8", errors="replace")
        image_urls: list[str] = []
        if asset_dir:
            asset_dir.mkdir(parents=True, exist_ok=True)
            copied: set[str] = set()
            for reference in re.findall(r"!\[[^\]]*\]\(([^)]+)\)", markdown):
                source_image = next(
                    (path for path in output_dir.rglob(Path(reference).name) if path.is_file()),
                    None,
                )
                if not source_image or source_image.name in copied:
                    continue
                shutil.copy2(source_image, asset_dir / source_image.name)
                copied.add(source_image.name)
                image_urls.append(f"{asset_url_prefix}/{source_image.name}")
            (asset_dir / "source.md").write_text(markdown, encoding="utf-8")
            self._persist_structured_output(output_dir, asset_dir)
        run = {
            "requestedProvider": self.selection.provider,
            "provider": "mineru",
            "mode": mode,
            "fallback": False,
            "output": "markdown",
            "startPage": start_page + 1,
            "endPage": None if end_page is None else end_page + 1,
            "imageUrls": image_urls,
        }
        attach_runtime_config(run, self.config_snapshot(provider="mineru"))
        return markdown[:40_000], run

    def _parse_cloud(
        self,
        source_path: Path,
        start_page: int,
        end_page: int | None,
        asset_dir: Path | None,
        asset_url_prefix: str,
    ) -> tuple[str, dict]:
        """Upload a local file to MinerU Precision Extract API and poll its result."""
        page_range = self._page_range(start_page, end_page)
        file_entry: dict[str, object] = {
            "name": source_path.name,
            "data_id": f"dotty-{source_path.stat().st_mtime_ns}",
            "is_ocr": True,
            **({"page_ranges": page_range} if page_range else {}),
        }
        created = self._cloud_json("/api/v4/file-urls/batch", method="POST", payload={
            "files": [file_entry],
            "model_version": os.getenv("MINERU_API_MODEL", "vlm").strip() or "vlm",
            "enable_formula": True,
            "enable_table": True,
            "language": "ch",
        })
        data = created.get("data") or {}
        upload_urls = data.get("file_urls") if isinstance(data, dict) else None
        batch_id = data.get("batch_id") if isinstance(data, dict) else None
        if not isinstance(upload_urls, list) or not upload_urls or not isinstance(batch_id, str):
            raise RuntimeError("MinerU 云 API 没有返回上传地址")

        file_bytes = source_path.read_bytes()
        for upload_url in upload_urls:
            if not isinstance(upload_url, str) or not upload_url.startswith("https://"):
                raise RuntimeError("MinerU 返回了无效的上传地址")
            upload_request = urllib.request.Request(
                upload_url, data=file_bytes, headers={"Content-Type": "application/octet-stream"}, method="PUT",
            )
            try:
                with urllib.request.urlopen(upload_request, timeout=120):
                    pass
            except (OSError, urllib.error.URLError) as error:
                raise RuntimeError("上传文件到 MinerU 失败") from error

        deadline = time.monotonic() + float(os.getenv("MINERU_API_TIMEOUT_SECONDS", "900"))
        interval = max(0.5, float(os.getenv("MINERU_API_POLL_INTERVAL_SECONDS", "3")))
        result_data: dict | None = None
        while time.monotonic() < deadline:
            result = self._cloud_json(f"/api/v4/extract-results/batch/{batch_id}")
            candidates = (result.get("data") or {}).get("extract_result")
            item = candidates[0] if isinstance(candidates, list) and candidates else None
            if isinstance(item, dict):
                state = item.get("state")
                if state == "done":
                    result_data = item
                    break
                if state == "failed":
                    raise RuntimeError(f"MinerU 云端解析失败：{str(item.get('err_msg') or '未知错误')[:240]}")
            time.sleep(interval)
        if result_data is None:
            raise RuntimeError("MinerU 云端解析超时")

        zip_url = result_data.get("full_zip_url")
        if not isinstance(zip_url, str) or not zip_url.startswith("https://"):
            raise RuntimeError("MinerU 没有返回解析结果地址")
        try:
            with urllib.request.urlopen(urllib.request.Request(zip_url), timeout=120) as response:
                zip_bytes = response.read()
        except (OSError, urllib.error.URLError) as error:
            raise RuntimeError("下载 MinerU 解析结果失败") from error

        with tempfile.TemporaryDirectory(prefix="dotty-mineru-api-") as output_dir:
            extracted_dir = Path(output_dir)
            self._extract_zip(zip_bytes, extracted_dir)
            return self._collect_mineru_output(
                extracted_dir,
                mode="precision-api",
                start_page=start_page,
                end_page=end_page,
                asset_dir=asset_dir,
                asset_url_prefix=asset_url_prefix,
                prefer_full_md=True,
                missing_error="MinerU 结果中没有 Markdown",
            )

    def parse(
        self,
        source_path: Path,
        start_page: int = 0,
        end_page: int | None = None,
        asset_dir: Path | None = None,
        asset_url_prefix: str = "",
    ) -> tuple[str, dict]:
        """调用 MinerU 解析指定页段，并把临时图片复制到持久化资源目录。"""
        command = self.mineru_command()
        if command is None and self.mineru_api_available():
            return self._parse_cloud(source_path, start_page, end_page, asset_dir, asset_url_prefix)
        if not command:
            raise RuntimeError("MinerU 尚未安装或配置云 API")
        page_args = ["-s", str(start_page), *(["-e", str(end_page)] if end_page is not None else [])]
        with tempfile.TemporaryDirectory(prefix="dotty-mineru-") as output_dir:
            completed = subprocess.run(
                [
                    str(command),
                    "-p", str(source_path), "-o", output_dir,
                    "-m", "auto", "-b", "pipeline", "-l", "ch", "-f", "true", "-t", "true",
                    *page_args,
                ],
                capture_output=True, text=True, timeout=15 * 60, check=False,
            )
            if completed.returncode != 0:
                detail = completed.stderr.strip() or completed.stdout.strip()
                raise RuntimeError(f"MinerU 解析失败：{detail[-1000:]}")
            return self._collect_mineru_output(
                Path(output_dir),
                mode="pipeline-auto",
                start_page=start_page,
                end_page=end_page,
                asset_dir=asset_dir,
                asset_url_prefix=asset_url_prefix,
            )

    def render_page_image(
        self, source_path: Path, page_number: int, asset_dir: Path, asset_url_prefix: str,
    ) -> tuple[str, str] | None:
        """把含矢量图的 PDF 页渲染成稳定题图，返回 Markdown 引用和 API URL。"""
        command = shutil.which("pdftoppm")
        if not command or page_number < 1:
            return None
        asset_dir.mkdir(parents=True, exist_ok=True)
        basename = f"rendered-page-{page_number:04d}"
        output_path = asset_dir / f"{basename}.png"
        if not output_path.is_file():
            completed = subprocess.run(
                [
                    command, "-f", str(page_number), "-l", str(page_number),
                    "-singlefile", "-png", "-r", "144",
                    str(source_path), str(asset_dir / basename),
                ],
                capture_output=True, text=True, timeout=90, check=False,
            )
            if completed.returncode != 0 or not output_path.is_file():
                output_path.unlink(missing_ok=True)
                return None
        return f"images/{output_path.name}", f"{asset_url_prefix}/{output_path.name}"


runtime = OcrRuntime()
