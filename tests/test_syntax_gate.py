"""语法闸门自身的回归测试。

这个文件存在的原因：语法检查用错 API 会静默失效。
实测对比（同一份"import 之后的 future import"）：

    ast.parse    -> 放行
    py_compile   -> 放行
    compile()    -> SyntaxError

所以 tools/syntax_check.py 必须用 compile()。这些用例锁住这个选择。
"""

from __future__ import annotations

import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
CHECKER = ROOT / "tools" / "syntax_check.py"
SCRATCH = ROOT / "lumen" / "core" / "_tmp_gate_case.py"

LEGAL_DOCSTRING_THEN_FUTURE = (
    '"""doc"""\n\nfrom __future__ import annotations\n\nx = 1\n'
)
ILLEGAL_AFTER_IMPORT = (
    '"""doc"""\n\nimport os\n\nfrom __future__ import annotations\n\nx = 1\n'
)
ILLEGAL_TWICE = (
    "from __future__ import annotations\n\nimport os\n"
    "from __future__ import annotations\n\nx = 1\n"
)


def _run() -> tuple[int, str]:
    r = subprocess.run([sys.executable, str(CHECKER)], cwd=ROOT,
                       capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return r.returncode, (r.stdout or "") + (r.stderr or "")


@pytest.mark.parametrize("name,src,should_fail", [
    ("docstring 后紧跟 future（合法）", LEGAL_DOCSTRING_THEN_FUTURE, False),
    ("import 之后写 future", ILLEGAL_AFTER_IMPORT, True),
    ("future 出现两次且第二处在语句后", ILLEGAL_TWICE, True),
])
def test_gate_detects_correctly(name, src, should_fail):
    try:
        SCRATCH.write_text(src, encoding="utf-8")
        code, out = _run()
    finally:
        SCRATCH.unlink(missing_ok=True)
    got_fail = code != 0
    assert got_fail == should_fail, "%s: 期望失败=%s 实际=%s\n%s" % (
        name, should_fail, got_fail, out[:400])


def test_compile_catches_what_ast_parse_misses():
    """锁住 API 选择：ast.parse 放行、compile 报错，所以只能用 compile。"""
    src = ILLEGAL_AFTER_IMPORT
    import ast

    ast.parse(src)              # 不抛，这是本测试要证明的
    with pytest.raises(SyntaxError):
        compile(src, "<test>", "exec")


def test_repo_clean():
    code, out = _run()
    assert code == 0, out[:600]
