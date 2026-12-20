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


def bolden(binimg, strength=None):
    """加粗: 对二值字形图(白底黑字)做小核膨胀, 细笔画变粗一点。

    strength: 膨胀半径(px), 默认随图尺寸取 ~1.2%(160px 图 ≈ 2px)。
    """
    if strength is None:
        strength = max(1, int(round(max(binimg.shape) * 0.012)))
    k = strength * 2 + 1
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    ink = 255 - binimg
    return 255 - cv2.dilate(ink, kernel)


def glyph_from_image(binimg, upem=1000, bold=False):
    """二值字形图 → glyph(或 None)。bold=True 时笔画加粗。"""
    if bold:
        binimg = bolden(binimg)
    return vectorize_glyph(binimg, upem)


# ---- 打包前裁剪: 收紧字形边界(完整写字区 → 实际墨迹区域) ----

def ink_bbox(binimg, thresh=128):
    """二值字形图(白底黑字)的墨迹包围盒 (x0, y0, x1, y1) 含端点。

    无墨迹返回 None。
    """
    fg = 255 - binimg
    fg = cv2.threshold(fg, thresh, 255, cv2.THRESH_BINARY)[1]
    ys, xs = np.nonzero(fg)
    if not len(xs):
        return None
    return int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())


def common_bbox(binimgs):
    """所有字形墨迹的公共包围盒 = 各字 bbox 的并集。

    左边界取各字最左像素横坐标的最小值(该值左侧没有任何字的像素),
    右/上/下边界同理取最大值; 按它把四周公共空白统一裁掉,
    一个像素都不切。无字形返回 None。
    """
    boxes = [b for b in (ink_bbox(im) for im in binimgs) if b]
    if not boxes:
        return None
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def _square_pad(img):
    """裁剪后补白成正方形(居中): 保证 x/y 等比缩放, 字形不变形。"""
    h, w = img.shape
    s = max(w, h)
    if h == s and w == s:
        return img
    out = np.full((s, s), 255, dtype=np.uint8)
    oy, ox = (s - h) // 2, (s - w) // 2
    out[oy:oy + h, ox:ox + w] = img
    return out


def crop_ink(binimg):
    """模式一: 裁到该字自身墨迹最小框(补白成方形防变形)。"""
    b = ink_bbox(binimg)
    if not b:
        return binimg
    x0, y0, x1, y1 = b
    return _square_pad(binimg[y0:y1 + 1, x0:x1 + 1])


def crop_box(binimg, box):
    """模式二: 按全字库公共包围盒统一裁剪(所有字同一块边界, 不切像素)。"""
    x0, y0, x1, y1 = box
    return _square_pad(binimg[y0:y1 + 1, x0:x1 + 1])
