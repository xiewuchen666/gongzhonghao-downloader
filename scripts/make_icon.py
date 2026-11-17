"""Convert the original Windows icon to a macOS icon using Pillow."""
from pathlib import Path
from PIL import Image

assets = Path(__file__).resolve().parents[1] / "assets"
with Image.open(assets / "wechat_downloader.ico") as source:
    source.convert("RGBA").resize((1024, 1024), Image.Resampling.LANCZOS).save(
        assets / "wechat_downloader.icns", format="ICNS"
    )
print("macOS icon ready")
