#!/usr/bin/env python3
"""语法自检：捕获 from __future__ 位置错误这类"只有编译期才报"的问题。

**为什么用 compile() 而不是 ast.parse / py_compile**（实测对比）：

| 用例 | ast.parse | py_compile | compile() |
|---|---|---|---|
| `import os` 之后写 `from __future__` | 放行 ✗ | 放行 ✗ | SyntaxError ✓ |

PEP 236 要求 future 语句出现在除文档字符串外的所有代码之前，这条规则
在**符号表/字节码生成阶段**检查，纯语法解析阶段看不到。而 py_compile
走的路径也不报——所以这两种都会漏。

漏掉的后果很隐蔽：PyInstaller 只给一条 WARNING，程序照常打包；运行到
那个模块才抛 SyntaxError，且只在打开对应格式时才触发（raw.py 坏了就
只让相机 RAW 静默失效）。所以必须进 CI 当闸门。

注意：文档字符串之后紧跟 future import 是**合法**的，不要误报。
"""

from __future__ import annotations

import pathlib
import sys


def check_file(path: pathlib.Path) -> str | None:
    try:
        src = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        return "无法按 UTF-8 读取: %s" % exc
    try:
        compile(src, str(path), "exec")
    except SyntaxError as exc:
        return "第 %s 行: %s" % (exc.lineno, exc.msg)
    except ValueError as exc:
        return "编译失败: %s" % exc
    return None


def main() -> int:
    roots = [p for p in (pathlib.Path("lumen"), pathlib.Path("tools"))
             if p.exists()]
    bad: list[tuple[str, str]] = []
    checked = 0

    for root in roots:
        for path in sorted(root.rglob("*.py")):
            checked += 1
            err = check_file(path)
            if err:
                bad.append((str(path), err))

    if bad:
        print("发现 %d 个语法错误：" % len(bad))
        for path, err in bad:
            print("  %s" % path)
            print("    %s" % err)
        return 1

    print("语法检查通过：%d 个文件" % checked)
    return 0


if __name__ == "__main__":
    sys.exit(main())
