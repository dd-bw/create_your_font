# -*- coding: utf-8 -*-
"""导入现成 TTF: 把字体字形渲染成二值图, 叠加进字库(cut/ 目录)。

- 只添加字库中尚不存在的字符, 已有的手写字形不会被覆盖(叠加=取并集);
- 渲染用 FreeType(PIL), 离线完成; 打包时与手写字形一起矢量化。
"""
import os

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from fontTools.ttLib import TTFont


def import_ttf_glyphs(ttf_path, cut_dir, size=320):
    """把 ttf_path 里的字形渲染成 cut/XXXX.png 叠加进字库。

    - 仅处理 BMP 内、可渲染出笔画的字符(控制符/空格/渲染为空的跳过);
    - 已存在 cut/XXXX.png 的字符视为手写字, 不覆盖;
    - 返回 (added, skipped): 新增字符数与因已存在而跳过的字符数。
    """
    font = TTFont(ttf_path)
    cps = sorted(set(font.getBestCmap().keys()))
    fpil = ImageFont.truetype(ttf_path, int(size * 0.8))
    added = skipped = 0
    for cp in cps:
        if not (0x20 <= cp <= 0xFFFF):
            continue
        path = os.path.join(cut_dir, "%04X.png" % cp)
        if os.path.exists(path):
            skipped += 1
            continue
        img = Image.new("L", (size, size), 255)
        d = ImageDraw.Draw(img)
        try:
            d.text((size // 2, size // 2), chr(cp), font=fpil,
                   fill=0, anchor="mm")
        except Exception:
            continue
        arr = np.array(img)
        if (arr < 200).mean() < 0.0005:    # 渲染为空(字体实际无此字形)
            continue
        img.save(path)
        added += 1
    return added, skipped
