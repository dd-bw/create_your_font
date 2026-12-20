# -*- coding: utf-8 -*-
"""字符清单管理: 文本/Unicode 范围 → 规范化字符列表(去重, 保序)。

支持的清单写法(可混用, 逐行解析):
    U+4E00-U+4E5F          ← Unicode 范围(闭区间)
    U+4F60                 ← 单个码点
    你,好,世,界            ← 半角逗号/空格分隔
    任意一段文字            ← 逐字符收录(自动去重)
空行与 # 开头的注释行被忽略。
标点符号(中文标点/全角符号)一律视为普通字符收录;
只有 空格/Tab/半角逗号 作为清单分隔符。
"""
import re

_RANGE_RE = re.compile(r"[Uu]\+?([0-9A-Fa-f]{4,6})\s*-\s*[Uu]\+?([0-9A-Fa-f]{4,6})$")
_CODE_RE = re.compile(r"[Uu]\+?([0-9A-Fa-f]{4,6})$")

_SEP = ", \t"                            # 仅 空格/Tab/半角逗号 是分隔符;
                                         # 中文标点(，。！?等)一律算字符


def parse_chars(text):
    """解析清单文本 → 去重保序的字符列表。"""
    seen, out = set(), []
    for raw_line in (text or "").splitlines():
        line = raw_line.split("#", 1)[0].strip()   # 行内注释截断
        if not line:
            continue
        for token in line.split():
            tok = token.strip()
            if not tok:
                continue
            m = _RANGE_RE.match(tok)
            if m:
                a, b = int(m.group(1), 16), int(m.group(2), 16)
                for cp in range(a, b + 1):
                    _add_char(seen, out, chr(cp))
                continue
            if _CODE_RE.match(tok):
                _add_char(seen, out, chr(int(_CODE_RE.match(tok).group(1), 16)))
                continue
            for ch in tok:
                if ch in _SEP:
                    continue
                _add_char(seen, out, ch)
    return out


def _add_char(seen, out, ch):
    if ch and ch not in seen and ch.isprintable() and not ch.isspace():
        seen.add(ch)
        out.append(ch)


def group_pages(chars, rows, cols):
    """按每页 rows×cols 把字符列表分页。"""
    per = max(1, rows * cols)
    return [chars[i:i + per] for i in range(0, len(chars), per)]


if __name__ == "__main__":
    chars = parse_chars("U+4E00-U+4E05\n你好,世界 # 测试\n你")
    print(len(chars), "".join(chars))
    assert chars == [chr(c) for c in range(0x4E00, 0x4E06)] + \
        ["你", "好", "世", "界"]
    print("chars.py self-test OK")
