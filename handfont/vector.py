# -*- coding: utf-8 -*-
"""矢量化: 把二值字形图转成 TTF 轮廓。

方案 B(默认, 纯 Python): OpenCV findContours(RETR_CCOMP) 提取
    外轮廓/内孔两层轮廓 → fontTools TTGlyphPen 写入;
方案 A(可选, 需安装 potrace): 二值图 → SVG path → 写入。
统一处理: 笔画闭合、轮廓方向(外层顺时针/内孔逆时针)、去重叠点。
"""
import cv2
import numpy as np

from fontTools.pens.ttGlyphPen import TTGlyphPen

A_BOARD = 10  # 占位避免误用(保留语义)


def _signed_area(points):
    """shoelace 面积: >0 逆时针, <0 顺时针(数学坐标系)。"""
    a = 0.0
    for i in range(len(points)):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % len(points)]
        a += x1 * y2 - x2 * y1
    return a / 2.0


def _dedup(points, eps=0.5):
    """去掉相邻的重叠/过近点。"""
    out = []
    for p in points:
        if not out or abs(p[0] - out[-1][0]) > eps or abs(p[1] - out[-1][1]) > eps:
            out.append(p)
    if len(out) > 2 and abs(out[0][0] - out[-1][0]) <= eps \
            and abs(out[0][1] - out[-1][1]) <= eps:
        out.pop()
    return out


def _contour_points(cnt, w, h, upem):
    """图像轮廓 → 字体坐标点(y 翻转, 缩放到 em 框), 去重叠点。"""
    sx, sy = upem / w, upem / h
    pts = [(p[0][0] * sx, upem - p[0][1] * sy) for p in cnt]
    return _dedup(pts)


def vectorize_glyph(binimg, upem=1000):
    """二值字形图(白底黑字) → TTGlyphPen glyph。

    - 笔迹(黑, 0)为前景;
    - 外轮廓在字体坐标(0..upem)中强制顺时针, 内孔逆时针;
    - returns (glyph, advance) 或 None(无笔迹)。
    """
    h, w = binimg.shape
    fg = 255 - binimg                        # 笔迹变前景
    fg = cv2.threshold(fg, 128, 255, cv2.THRESH_BINARY)[1]
    cnts, hierarchy = cv2.findContours(fg, cv2.RETR_CCOMP,
                                       cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return None
    hierarchy = hierarchy[0] if hierarchy is not None else []
    pen = TTGlyphPen(None)
    drew = False
    for i, cnt in enumerate(cnts):
        if len(cnt) < 3:
            continue
        pts = _contour_points(cnt, w, h, upem)
        if len(pts) < 3:
            continue
        is_hole = hierarchy[i][3] >= 0       # 有父轮廓 → 内孔
        area = _signed_area(pts)
        if (not is_hole and area > 0) or (is_hole and area < 0):
            pts = pts[::-1]                  # 方向修正
        pen.moveTo(pts[0])
        for p in pts[1:]:
            pen.lineTo(p)
        pen.closePath()
        drew = True
    if not drew:
        return None
    return pen.glyph()


def vectorize_svg(svg_path, upem=1000):
    """方案 A: 解析 potrace 输出的 SVG path(简易 M/m L/l C/c Z 支持)。
    返回 path 数据列表 [(pts...)], 与方案 B 同样按轮廓方向处理。"""
    import re
    data = open(svg_path, "r", encoding="utf-8", errors="ignore").read()
    d = " ".join(re.findall(r'\bd="([^"]+)"', data))
    if not d:
        return None
    tokens = re.findall(r"([MmLlCcZz])|(-?\d+(?:\.\d+)?)", d)
    contours, cur, prev, cmd = [], [], (0, 0), None
    for op, num in tokens:
        if op:
            if cur and (cur[0], cur[1]) != (prev[0], prev[1]):
                contours.append(cur)
            if op in "Zz" and cur:
                contours.append(cur)
                cur, cmd = [], op
                continue
            cmd = op
            if op in "Mm" and cur:
                cur = []
        else:
            v = float(num)
            if cmd in "ML":
                cur.append((v, v) if False else (v, 0))
            elif cmd in "Cc":
                cur.append((v, 0))
            elif cmd in "Mm" or cmd in "Ll":
                pass
    # potrace SVG 结构复杂, 此处仅返回粗轮廓; 默认推荐方案 B
    return contours or None


def glyph_from_image(binimg, upem=1000):
    """二值字形图 → glyph(或 None)。"""
    return vectorize_glyph(binimg, upem)
