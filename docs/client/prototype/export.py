"""Write the offline prototype as a portable HTML document to stdout."""
from base64 import b64encode
from hashlib import sha256
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent


def digest(code):
    return "'sha256-" + b64encode(sha256(code.encode()).digest()).decode() + "'"


def render():
    html = (HERE / "index.html").read_text(encoding="utf-8")
    logo = "../../../frontend/overlay/public/assets/usdb/logo.png"
    html = html.replace(f'<link rel="icon" href="{logo}">', "")
    html = html.replace(logo, data_uri(logo, "image/png"))
    css = (HERE / "style.css").read_text(encoding="utf-8")
    html = html.replace('<link rel="stylesheet" href="style.css">', f"<style>{css}</style>")
    html = html.replace("style-src 'self'", "style-src " + digest(css))
    illustration = data_uri("blocks.svg", "image/svg+xml")
    scripts = []
    for name in ("sample.js", "app.js"):
        html = html.replace(f'<script defer src="{name}"></script>', "")
        js = (HERE / name).read_text(encoding="utf-8")
        scripts.append(js.replace("blocks.svg", illustration))
    html = html.replace("script-src 'self'", "script-src " + " ".join(map(digest, scripts)))
    html = html.replace("img-src 'self'", "img-src data:")
    return html.replace("</body>", "".join(f"<script>{js}</script>" for js in scripts) + "</body>")


def data_uri(path, mime):
    encoded = b64encode((HERE / path).read_bytes()).decode()
    return f"data:{mime};base64,{encoded}"


if __name__ == "__main__":
    sys.stdout.buffer.write(render().encode("utf-8"))
