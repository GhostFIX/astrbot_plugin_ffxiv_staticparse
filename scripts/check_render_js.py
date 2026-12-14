"""出图页内联 module 脚本抽取 + node --check。"""
import re
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
failures = []
for html in sorted((root / "render_pages").glob("*.html")):
    text = html.read_text(encoding="utf-8")
    for index, block in enumerate(re.findall(r'<script type="module">(.*?)</script>', text, re.S)):
        tmp = root / "scripts" / f".check-{html.stem}-{index}.mjs"
        tmp.write_text(block, encoding="utf-8")
        result = subprocess.run([r"J:\KimiData\daimon-share\daimon\command-process-owner\bin\node.exe", "--check", str(tmp)], capture_output=True, text=True)
        tmp.unlink(missing_ok=True)
        if result.returncode != 0:
            failures.append((html.name, index, result.stderr))
            print(f"FAIL {html.name}#{index}\n{result.stderr}")
        else:
            print(f"OK {html.name}#{index}")
sys.exit(1 if failures else 0)
