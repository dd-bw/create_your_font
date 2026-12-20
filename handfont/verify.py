# -*- coding: utf-8 -*-
"""验证与安装: 读回 TTF, 检查 cmap 覆盖率与字形数量。"""


def verify_ttf(ttf_path, expected_chars):
    """expected_chars: mapping 里的字符列表。

    返回 {"total", "found", "missing", "glyphs"}。
    """
    from fontTools.ttLib import TTFont
    f = TTFont(ttf_path)
    cmap = f.getBestCmap()
    found, missing = [], []
    for ch in expected_chars:
        if ord(ch) in cmap:
            found.append(ch)
        else:
            missing.append(ch)
    return {"total": len(expected_chars),
            "found": len(found),
            "missing": "".join(missing),
            "glyphs": f["maxp"].numGlyphs}


def render_check(ttf_path, codepoints, px=200):
    """渲染级校验: 用 FreeType 逐字光栅化, 找渲染为空/几乎空的字形。

    返回 {"broken": [字符...], "ink": {字符: 黑像素占比}}。
    ink < 0.0005 视为渲染为空(轮廓丢失或方向错误)。
    """
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    font = ImageFont.truetype(ttf_path, px)
    ink, broken = {}, []
    for cp in codepoints:
        ch = chr(cp)
        img = Image.new("L", (px * 2, px * 2), 255)
        ImageDraw.Draw(img).text((px // 2, px // 2), ch, font=font, fill=0)
        ratio = (np.array(img) < 200).mean()
        ink[ch] = round(float(ratio), 5)
        if ratio < 0.0005:
            broken.append(ch)
    return {"broken": broken, "ink": ink}


if __name__ == "__main__":
    import sys
    path = sys.argv[1] if len(sys.argv) > 1 else "output/MyFont.ttf"
    chars = sys.argv[2] if len(sys.argv) > 2 else ""
    r = verify_ttf(path, chars)
    print(r)
