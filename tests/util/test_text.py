"""文本工具：安全文件名。"""

from __future__ import annotations

from course2md.util.text import safe_name


def test_safe_name_strips_illegal_chars():
    # 末尾的下划线一并去掉，避免 Windows 上带尾点的文件名
    assert safe_name('a/b:c*d?"e"') == "a_b_c_d_e"
    assert safe_name("   ") == "course"
