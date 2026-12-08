#!/usr/bin/env python3
"""在 CI 里决定版本号、tag 与是否预发布，并写入 GITHUB_OUTPUT。

单独成文件的原因：塞在 workflow 的 bash heredoc 里时，嵌套引号
（Python 正则里的 ['"]、f-string）会被 shell 吃掉，报
"syntax error: unexpected end of file"，且难以定位。
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path


def base_version() -> str:
    p = Path("lumen/_version.py")
    if not p.exists():
        return "0.1.0"
    m = re.search(r"VERSION\s*=\s*['\"]([^'\"]+)", p.read_text(encoding="utf-8"))
    return m.group(1) if m else "0.1.0"


def main() -> int:
    ref_type = os.environ.get("GITHUB_REF_TYPE", "")
    ref_name = os.environ.get("GITHUB_REF_NAME", "")
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    run_number = os.environ.get("GITHUB_RUN_NUMBER", "0")
    manual_version = os.environ.get("INPUT_VERSION", "").strip()
    manual_pre = os.environ.get("INPUT_PRERELEASE", "").strip().lower()

    base = base_version()

    if ref_type == "tag" and ref_name:
        ver = ref_name[1:] if ref_name.startswith("v") else ref_name
        tag = "v" + ver
        pre = "false"
        is_tag = "true"
    elif event == "workflow_dispatch" and manual_version:
        ver = manual_version
        tag = "v" + ver
        pre = "true" if manual_pre in ("true", "1", "yes") else "false"
        is_tag = "false"
    else:
        ver = "%s.%s" % (base, run_number)
        tag = "v" + ver
        pre = "true"
        is_tag = "false"

    out = {
        "version": ver,
        "tag": tag,
        "prerelease": pre,
        "is_tag": is_tag,
    }

    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as f:
            for k, v in out.items():
                f.write("%s=%s\n" % (k, v))

    print("base_version = %s" % base)
    print("version      = %s" % ver)
    print("tag          = %s" % tag)
    print("prerelease   = %s" % pre)
    print("is_tag       = %s" % is_tag)
    return 0


if __name__ == "__main__":
    sys.exit(main())
