"""Local IS-Net foreground segmentation. Never downloads models at runtime."""
from functools import lru_cache
from pathlib import Path
import os
import tempfile

import numpy as np
from PIL import Image, ImageOps, ImageChops


@lru_cache(maxsize=1)
def _session():
    import onnxruntime as ort
    model = Path(__file__).resolve().parent / "models" / "background" / "isnet-general-use.onnx"
    if not model.is_file():
        raise FileNotFoundError("缺少离线去背景模型，请重新安装完整安装包。")
    settings = ort.SessionOptions()
    settings.intra_op_num_threads = min(4, os.cpu_count() or 1)
    return ort.InferenceSession(str(model), sess_options=settings, providers=["CPUExecutionProvider"])


def run(source: Path, output: Path, emit) -> dict:
    if source.suffix.lower() not in {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}:
        raise ValueError("智能去背景仅支持图片，请先将 PDF 导出为图片。")
    if output.exists():
        raise FileExistsError("输出文件已存在，请选择新的文件名。")
    emit(5, "正在加载离线去背景模型…")
    session = _session()
    with Image.open(source) as opened:
        if getattr(opened, "n_frames", 1) > 1:
            raise ValueError("智能去背景请使用单帧图片；多页 TIFF 请先拆成单张图片。")
        rgba = ImageOps.exif_transpose(opened).convert("RGBA")
    rgb = Image.new("RGB", rgba.size, "white")
    rgb.paste(rgba, mask=rgba.getchannel("A"))
    pixels = np.asarray(rgb.resize((1024, 1024), Image.Resampling.LANCZOS), dtype=np.float32)
    tensor = np.transpose(pixels / max(float(pixels.max()), 1.0) - 0.5, (2, 0, 1))[None]
    emit(20, "正在识别图片主体，复杂图片请稍候…")
    prediction = session.run([session.get_outputs()[0].name], {session.get_inputs()[0].name: tensor})[0][0, 0]
    low, high = float(prediction.min()), float(prediction.max())
    if high - low < 1e-7:
        raise ValueError("未能识别清晰主体，请尝试主体更明确的图片。")
    alpha = np.clip((prediction - low) / (high - low) * 255, 0, 255).astype(np.uint8)
    mask = Image.fromarray(alpha).resize(rgba.size, Image.Resampling.LANCZOS)
    rgba.putalpha(ImageChops.multiply(mask, rgba.getchannel("A")))
    emit(90, "正在保存透明 PNG…")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ocr-cutout-", dir=output.parent) as tmp:
        pending = Path(tmp) / "result.png"
        rgba.save(pending, format="PNG")
        os.replace(pending, output)
    return {"width": rgba.width, "height": rgba.height, "transparent": True}
