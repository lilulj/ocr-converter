"""Offline illumination correction for photographed paper documents."""
from pathlib import Path
import os
import tempfile

import cv2
import numpy as np
from PIL import Image, ImageOps

IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}


def enhance(image: Image.Image, style: str = "color") -> Image.Image:
    if style not in {"color", "bw"}:
        raise ValueError("请选择彩色增强或黑白扫描。")
    rgba = ImageOps.exif_transpose(image).convert("RGBA")
    rgb = Image.new("RGB", rgba.size, "white")
    rgb.paste(rgba, mask=rgba.getchannel("A"))
    pixels = np.asarray(rgb)
    height, width = pixels.shape[:2]
    if min(height, width) < 32:
        raise ValueError("图片太小，请使用清晰的文档照片。")
    gray = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
    if np.percentile(gray, 95) < 12:
        raise ValueError("照片过暗，无法可靠增强，请使用曝光更清晰的原图。")
    # Estimate slowly varying paper illumination after removing narrow ink strokes.
    scale = min(1.0, 1400 / max(height, width))
    small = cv2.resize(gray, (max(1, round(width * scale)), max(1, round(height * scale))), interpolation=cv2.INTER_AREA)
    radius = max(15, round(min(small.shape) * 0.035)) | 1
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (radius, radius))
    paper = cv2.morphologyEx(small, cv2.MORPH_CLOSE, kernel, borderType=cv2.BORDER_REPLICATE)
    paper = cv2.GaussianBlur(paper, (0, 0), max(3, radius / 3))
    background = cv2.resize(paper, (width, height), interpolation=cv2.INTER_LINEAR).astype(np.float32)
    # A global white balance reduces warm/cool lighting without separately erasing colored ink.
    channel_white = np.percentile(pixels.reshape(-1, 3)[::max(1, pixels.size // 600000)], 98, axis=0)
    balance = np.max(channel_white) / np.maximum(channel_white, 16)
    corrected = pixels.astype(np.float32) * balance * (250 / np.maximum(background, 16))[..., None]
    corrected = np.clip((corrected - 8) * (255 / 242), 0, 255).astype(np.uint8)
    if style == "bw":
        clean_gray = cv2.cvtColor(corrected, cv2.COLOR_RGB2GRAY)
        block = min(61, min(height, width) // 2 * 2 - 1)
        binary = cv2.adaptiveThreshold(clean_gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, block, 13)
        return Image.fromarray(binary)
    return Image.fromarray(corrected)


def run(source: Path, output: Path, emit, options: dict | None = None) -> dict:
    if source.suffix.lower() not in IMAGE_TYPES:
        raise ValueError("拍照文档增强仅支持图片，请先将 PDF 导出为图片。")
    if output.exists():
        raise FileExistsError("输出位置已存在，请选择新的文件名。")
    style = (options or {}).get("enhance_style", "color")
    emit(10, "正在读取文档照片…")
    with Image.open(source) as opened:
        if getattr(opened, "n_frames", 1) > 1:
            raise ValueError("文档增强请使用单帧图片；多页 TIFF 请先拆成单张图片。")
        emit(25, "正在均衡亮度、淡化阴影和纸张底色…")
        result = enhance(opened, style)
    emit(90, "正在保存扫描效果图片…")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ocr-enhance-", dir=output.parent) as tmp:
        pending = Path(tmp) / "result.png"
        result.save(pending, format="PNG")
        os.replace(pending, output)
    return {"width": result.width, "height": result.height, "enhance_style": style}
