# -*- coding: utf-8 -*-
"""TTF 打包: fontTools.fontBuilder.FontBuilder。

- unitsPerEm=1000, ascent=880, descent=-120;
- glyph 名直接用 4 位 hex 的 code_point, cmap 按 code_point 一一写入;
- 用户没写的字符自动跳过(cmap 不含), 保证字符与字形一一对应。
"""
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import newTable

import time

FONT_NAME = "MyHandFont"
VERSION = "1.0"


def build_ttf(ttf_path, glyphs, font_name=FONT_NAME, upem=1000):
    """glyphs: {code_point: glyph} → 写出 TTF。返回字形数量。"""
    if not glyphs:
        raise ValueError("没有任何字形可打包(请先完成手写与裁切)。")
    # 版本串带构建时间: 避免系统字体缓存继续供旧字形
    version = "%s build %s" % (VERSION, time.strftime("%Y%m%d%H%M%S"))
    fb = FontBuilder(upem, isTTF=True)
    order = sorted(glyphs)
    # 规范要求 glyf 第 0 个字形必须是 .notdef(空)——
    # 否则 fontTools 会把第一个字形顶替成 .notdef, cmap 首项丢失
    glyph_order = [".notdef"] + ["uni%s" % format(cp, "04X") for cp in order]
    fb.setupGlyphOrder(glyph_order)
    fb.setupCharacterMap({cp: "uni%s" % format(cp, "04X") for cp in order})
    glyphs_out = {".notdef": empty_glyph()}
    for cp in order:
        glyphs_out["uni%s" % format(cp, "04X")] = glyphs[cp]
    fb.setupGlyf(glyphs_out)
    metrics = {g: (upem, 0) for g in glyph_order}   # 全角: advance=upem
    fb.setupHorizontalMetrics(metrics)
    fb.setupHorizontalHeader(ascent=880, descent=-120)
    fb.setupNameTable({"familyName": font_name,
                       "styleName": "Regular",
                       "fullName": "%s Regular" % font_name,
                       "psName": font_name,
                       "version": "Version %s" % version})
    fb.setupOS2(sTypoAscender=880, sTypoDescender=-120,
                sTypoLineGap=0, usWinAscent=880, usWinDescent=120)
    # OTS(浏览器字体校验)要求必需的 post 表, 缺失会被整体拒绝
    post = newTable("post")
    post.formatType = 2.0
    post.glyphOrder = glyph_order
    post.italicAngle = 0
    post.underlinePosition = -150
    post.underlineThickness = 50
    post.isFixedPitch = 0
    post.minMemType42 = post.maxMemType42 = 0
    post.minMemType1 = post.maxMemType1 = 0
    post.extraNames = []
    post.mapping = {}
    fb.font["post"] = post
    fb.save(ttf_path)
    return len(order)


def glyph_from_bin(binimg, upem=1000):
    """便捷入口: 二值字形图 → TTGlyphPen glyph(供 build 使用)。"""
    pen = TTGlyphPen(None)
    return pen


def empty_glyph(upem=1000):
    pen = TTGlyphPen(None)
    return pen.glyph()
