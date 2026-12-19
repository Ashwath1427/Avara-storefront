"""Report-only policy for the storefront's static inline scripts."""
import base64
import hashlib
import re
from pathlib import Path


def script_hashes(root: Path) -> list[str]:
    hashes = set()
    for page in [*root.glob('*.html'), *root.glob('site3d/index.html'), *root.glob('owner/*.html')]:
        # HTML parsers normalize newlines before checking CSP hashes.
        text = page.read_text(encoding='utf-8-sig')
        for attrs, body in re.findall(r'<script\b([^>]*)>(.*?)</script\s*>', text, re.I | re.S):
            if re.search(r'\bsrc\s*=', attrs, re.I) or not body:
                continue
            digest = base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
            hashes.add("'sha256-" + digest + "'")
    return sorted(hashes)


def report_policy(root: Path) -> str:
    scripts = " ".join(script_hashes(root))
    return (
        "default-src 'none'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; "
        "form-action 'self'; "
        f"script-src 'self' {scripts} https://accounts.google.com https://apis.google.com https://ssl.gstatic.com; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; "
        "img-src 'self' data: blob: https://www.gstatic.com; "
        "media-src 'self' blob:; worker-src 'self' blob:; manifest-src 'self'; "
        "connect-src 'self' wss://avara-storefront.onrender.com https://www.googleapis.com "
        "https://oauth2.googleapis.com https://accounts.google.com https://apis.google.com; "
        "frame-src https://accounts.google.com https://docs.google.com https://apis.google.com; "
        "report-uri /api/csp-report"
    )
