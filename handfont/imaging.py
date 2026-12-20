# -*- coding: utf-8 -*-
"""图像采集与预处理: Otsu 高对比二值化 → QR 寻像图形扫描线检测 → 透视矫正。

检测采用 QR 码标准的寻像图形扫描方案(只检测不解码):
逐行扫描黑白段长, 命中 黑:白:黑:白:黑 = 1:1:3:1:1 比例的位置即
定位符中心; 再沿候选所在列做纵向扫描确认并求纵向中心; 聚类去重。
"""
import cv2
import numpy as np

from . import sheet as sheet_layout

# 300 DPI 的 A4 目标分辨率(宽, 高)
TARGET_DPI = 300
TARGET_W = int(210 / 25.4 * TARGET_DPI)   # ≈ 2480
TARGET_H = int(297 / 25.4 * TARGET_DPI)   # ≈ 3508


def _ratio_candidates_1d(bits, offset=0):
    """一维黑白段比扫描: 命中 1:1:3:1:1 → [(center_px, unit_px)]。

    bits: 0/1 数组(1=黑)。QR 寻像图形的横竖剖面均为
    黑(1)白(1)黑(3)白(1)黑(1), 以中间黑段(3 单位)定单位宽度。
    """
    n = len(bits)
    if n < 7:
        return []
    b = np.asarray(bits, dtype=np.int8)
    edges = np.flatnonzero(np.diff(b)) + 1
    starts = np.concatenate(([0], edges))
    lens = np.diff(np.concatenate(([0], edges, [n])))
    if len(lens) < 5:
        return []
    first = bool(b[0])                   # 第 0 段的颜色, 之后黑白交替
    types = np.zeros(len(lens), dtype=bool)
    types[0::2] = first
    types[1::2] = not first
    out = []
    for i in range(len(lens) - 4):
        if not (types[i] and not types[i + 1] and types[i + 2]
                and not types[i + 3] and types[i + 4]):
            continue
        b1, w1, b2, w2, b3 = lens[i:i + 5]
        if b2 < 3:                       # 黑心至少 3px
            continue
        unit = b2 / 3.0
        if unit < 1.5:
            continue
        if (0.25 < b1 / unit < 2.2 and 0.25 < w1 / unit < 2.2 and
                0.25 < w2 / unit < 2.2 and 0.25 < b3 / unit < 2.2):
            out.append((starts[i + 2] + b2 / 2.0 + offset, unit))
    return out


def detect_marks(gray):
    """QR 寻像图形检测(只检测不解码, 标准 1:1:3:1:1 扫描线方案)。

    逐行扫描黑白段长, 命中 1:1:3:1:1 的记录候选; 再沿候选所在列
    做纵向扫描确认并求纵向中心; 聚类去重。
    返回 [(cx, cy, kind, unit_px)], kind 恒为 'finder',
    unit_px = 定位符的单模块宽度。
    """
    # 定位符检测保留自适应 Otsu(内部机制); 输出字形的黑白边界
    # 由 extract._otsu 固定为 #848484(132)
    _, bw = cv2.threshold(gray, 0, 255,
                          cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    dark = (bw > 0).astype(np.uint8)
    h, w = dark.shape
    cands = []
    for y in range(h):
        for cx, unit in _ratio_candidates_1d(dark[y], 0):
            cands.append((cx, y, unit))
    # 纵向确认: 沿候选所在列再扫一次 1:1:3:1:1, 求纵向中心
    confirmed = []
    for cx, y, unit in cands:
        xi = int(round(cx))
        y0 = max(0, y - int(unit * 8))
        y1 = min(h, y + int(unit * 8) + 1)
        vc = _ratio_candidates_1d(dark[y0:y1, xi], y0)
        best = None
        for vyy, vu in vc:
            d = abs(vyy - y)
            if best is None or d < best[0]:
                best = (d, vyy)
        if best is None or best[0] > unit * 1.5:
            continue
        vy = int(round(best[1]))
        # 横向精化: 在确认行重扫 1:1:3:1:1, 消除条码/标签等邻域内容
        # 把簇质心拉偏的偏置(否则矫正后残余 2~3° 旋转)
        x0 = max(0, xi - int(unit * 8))
        x1 = min(w, xi + int(unit * 8) + 1)
        bx, bu = cx, unit
        bd = None
        for hxx, hu in _ratio_candidates_1d(dark[vy, x0:x1], x0):
            d = abs(hxx - cx)
            if bd is None or d < bd[0]:
                bd = (d, hxx, hu)
        if bd is not None and bd[0] <= unit * 1.5:
            bx, bu = bd[1], bd[2]
        confirmed.append((bx, vy, bu))
    # 聚类去重: 相距 < 3 单位且单位宽度相近的候选合并为同一定位符
    # (单位差异大的是条码/标签笔画等垃圾候选,绝不能并入真定位符簇)
    confirmed.sort()
    out = []
    used = [False] * len(confirmed)
    for i in range(len(confirmed)):
        if used[i]:
            continue
        cx, cy, unit = confirmed[i]
        used[i] = True
        gx, gy, gu, gn = [cx], [cy], [unit], 1
        for j in range(i + 1, len(confirmed)):
            if used[j]:
                continue
            if (abs(confirmed[j][0] - cx) < unit * 3
                    and abs(confirmed[j][1] - cy) < unit * 3
                    and confirmed[j][2] < unit * 1.4):
                used[j] = True
                gx.append(confirmed[j][0])
                gy.append(confirmed[j][1])
                gu.append(confirmed[j][2])
                gn += 1
        out.append((sum(gx) / gn, sum(gy) / gn, "finder", sum(gu) / gn * 7))
    # 单位一致性过滤: 剔除与中位单位差异过大的垃圾簇
    if out:
        med = float(np.median([c[3] for c in out]))
        out = [c for c in out if 0.7 * med <= c[3] <= 1.4 * med]
    return out


def preprocess(image_path):
    """读图 → 检测定位符 → 返回 (灰度图, 定位符列表, mm_per_px)。

    不做整页透视矫正: 裁剪以每个字框自身的定位符为准(在原始照片
    坐标上进行), 因此支持只拍部分页面的照片。
    mm_per_px = 照片上每个像素对应的毫米数(由定位符尺寸推算)。
    """
    gray = cv2.imdecode(np.fromfile(str(image_path), dtype=np.uint8),
                        cv2.IMREAD_GRAYSCALE)
    if gray is None:
        raise ValueError("无法读取图片: %s" % image_path)
    # 低分辨率照片先放大: 定位符白环只有 ~0.7mm, 小图上会因插值糊掉
    if gray.shape[1] < 1800:
        gray = cv2.resize(gray, (gray.shape[1] * 2, gray.shape[0] * 2),
                          interpolation=cv2.INTER_CUBIC)
    finders = detect_marks(gray)
    if len(finders) < 3:
        raise ValueError(
            "定位符不足: 只找到 %d 个(每框 3 个)。"
            "请确保画面里至少有一个完整的字框(左上/右上/左下定位标记)。"
            % len(finders))
    unit = float(np.median([m[3] for m in finders]))
    return gray, finders, sheet_layout.FINDER / unit


def mm_to_px(mm_val, dpi=TARGET_DPI):
    """毫米 → 像素(按目标 DPI)。"""
    return int(round(mm_val / 25.4 * dpi))
