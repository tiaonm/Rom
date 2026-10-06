"""后端管理的本地目录和已安装工具位置。

集中处理路径发现、目录创建和可选 OCR/图像能力，使路由不再散布系统路径
判断。Pillow 与 pytesseract 仍是可选能力，缺失时应返回可解释的降级结果。
"""

import base64
import os
from pathlib import Path
import re
import shutil
from typing import Any, List
import urllib.parse


class LocalResources:
    """解析并缓存后端可使用的文件系统资源与本机工具路径。"""

    def __init__(self, settings: Any, backend_directory: Path) -> None:
        self.settings = settings
        self.backend_directory = backend_directory

    def data_directory(self) -> Path:
        database_url = self.settings.database_url
        if database_url.startswith("sqlite:///"):
            return Path(urllib.parse.unquote(database_url.removeprefix("sqlite:///"))).parent
        return self.backend_directory / "data"

    def captures_directory(self) -> Path:
        directory = self.data_directory() / "captures"
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def chat_uploads_directory(self) -> Path:
        directory = self.data_directory() / "chat_uploads"
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def tessdata_directory(self) -> Path:
        configured = os.environ.get("ASTRA_TESSDATA_DIR", r"C:\AstraControlData\tessdata")
        directory = Path(configured)
        if directory.is_dir():
            return directory
        fallback = self.data_directory() / "tessdata"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback

    def configure_tesseract(self, pytesseract_module: Any) -> None:
        candidates = [
            shutil.which("tesseract"),
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        ]
        executable = next((item for item in candidates if item and Path(item).is_file()), None)
        if not executable:
            raise pytesseract_module.TesseractNotFoundError("Tesseract executable was not found")
        pytesseract_module.pytesseract.tesseract_cmd = str(executable)
        tessdata = self.tessdata_directory()
        if not (tessdata / "eng.traineddata").is_file():
            raise RuntimeError("项目 OCR 语言数据不完整，缺少 eng.traineddata")
        os.environ["TESSDATA_PREFIX"] = str(tessdata) + os.sep
        return tessdata

    @staticmethod
    def prepare_chat_image_for_ocr(source_image: Any) -> Any:
        from PIL import ImageOps

        image = ImageOps.exif_transpose(source_image).convert("L")
        if max(image.size) < 1800:
            image = image.resize((image.width * 2, image.height * 2), resample=image.Resampling.LANCZOS)
        return ImageOps.autocontrast(image, cutoff=1)

    def load_chat_vision_images(self, attachments: Any) -> List[str]:
        if not isinstance(attachments, list):
            return []
        image_payloads: List[str] = []
        for attachment in attachments[:4]:
            if not isinstance(attachment, dict) or attachment.get("input_mode") != "vision":
                continue
            attachment_id = str(attachment.get("attachment_id", ""))
            if not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", attachment_id):
                continue
            matches = list(self.chat_uploads_directory().glob(f"*-{attachment_id}.*"))
            if len(matches) != 1 or not matches[0].is_file() or matches[0].stat().st_size > 8 * 1024 * 1024:
                continue
            image_payloads.append(base64.b64encode(matches[0].read_bytes()).decode("ascii"))
        return image_payloads

    @staticmethod
    def find_tshark() -> str | None:
        candidates = [
            shutil.which("tshark"),
            r"C:\Program Files\Wireshark\tshark.exe",
            r"C:\Program Files (x86)\Wireshark\tshark.exe",
        ]
        return next((candidate for candidate in candidates if candidate and Path(candidate).is_file()), None)

    @staticmethod
    def find_colasoft_capsa() -> str | None:
        candidates = [
            r"D:\科来网络分析系统\CSNAS\Csnas.exe",
            r"C:\Program Files\科来网络分析系统\CSNAS\Csnas.exe",
            r"C:\Program Files (x86)\科来网络分析系统\CSNAS\Csnas.exe",
        ]
        return next((candidate for candidate in candidates if Path(candidate).is_file()), None)
