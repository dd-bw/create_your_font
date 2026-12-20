# -*- coding: utf-8 -*-
"""从照片/扫描图中按字框自身的定位符裁出手写汉字。

识别流程(与整页布局解耦, 支持只拍部分页面):
检测定位符 → 旋转±45°容错的 L 形粗配对 → 逐框用本框检出的
四个角点(TL/TR/BL 定位符 + 右下角小黑点)构造透视变换, 把变形
四边形映射到标准正方形(二维码式转正; 纸是平的假设下可完整纠正
倾斜与近大远小) → 矫正图上以四边交替环校验框位(防三点错位假框)
→ 读条码 → 按码点裁剪保存。
"""
import os
import cv2
import numpy as np
from .imaging import detect_marks
from . import sheet as layout

RENDER_PX_MM = 8  # 矫正画布分辨率(px/mm)


def _otsu(roi):
    """局部二值化: 黑白边界固定 #848484(132)。

    灰度 < 132 判黑(笔迹), ≥ 132 判白(纸面)。
    """
    _, b = cv2.threshold(roi, 0x84, 255, cv2.THRESH_BINARY)
    return b


def read_barcode_band(band):
    """对已矫正的条码带解码 → 4 位 hex, 失败返回 None。

    使用现成的离线读取器 zxing-cpp(条码为 Code128 标准)。
    条码带四周补白边(静区)并开启增强/降采样模式,
    兼容倾斜与低分辨率照片。
    """
    import zxingcpp
    padded = cv2.copyMakeBorder(band, 8, 8, 8, 8,
                                cv2.BORDER_CONSTANT, value=255)
    # Code128 模块在矫正图上仅 ~2px, 放大 3 倍到 zxing 可读尺度
    padded = cv2.resize(padded, None, fx=3, fy=3,
                        interpolation=cv2.INTER_CUBIC)
    try:
        res = zxingcpp.read_barcodes(padded)
    except Exception:
        return None
    for x in res:
        t = x.text.strip().upper()
        if len(t) == 4 and all(ch in "0123456789ABCDEF" for ch in t):
            return t
    return None


def _pair_cells(finders):
    """粗配对(旋转±45°/局部尺度容错): 每个定位符视作左上锚点, 在右侧
    ±45° 扇形与下方 ±45° 扇形内逐组尝试距离≈(WRITE+F)×局部比例的定位符
    组合为右上/左下, 构成 L 形候选。返回 [(tl, tr, bl)] (px)。

    注意: Micro QR 的角块图案与真定位符尺寸接近(约 0.8 倍), 可能比真
    右上更近——因此不能只取最近的一个, 必须按距离逐组尝试所有候选组合,
    每组过"两腿等长+互相垂直"校验, 保证每个由不同角点组成的字框都能
    得到属于自己的一组矫正参数。"""
    D = layout.WRITE + layout.FINDER
    fs = [(f[0], f[1], f[3]) for f in finders]
    out = []
    seen = set()
    for ax, ay, au in fs:
        if (int(ax), int(ay)) in seen:
            continue
        s0 = au / 7.0 / layout.MODULE     # 该定位符的局部像素密度(px/mm)
        d0 = D * s0
        lo, hi = (0.6 * d0) ** 2, (1.5 * d0) ** 2
        tr_c, bl_c = [], []
        for bx, by, bu in fs:
            if (bx, by) == (ax, ay):
                continue
            dx, dy = bx - ax, by - ay
            d2 = dx * dx + dy * dy
            if d2 < lo or d2 > hi:
                continue
            if dx > 0 and abs(dy) <= dx:      # 右侧 ±45° 扇形
                tr_c.append((d2, bx, by))
            elif dy > 0 and abs(dx) <= dy:    # 下方 ±45° 扇形
                bl_c.append((d2, bx, by))
        if not tr_c or not bl_c:
            continue
        tr_c.sort(key=lambda t: t[0])
        bl_c.sort(key=lambda t: t[0])
        found = []
        for d2t, tx, ty in tr_c:              # 距离近的组合优先
            for d2b, cx, cy in bl_c:
                # L 形两腿须等长(容差 2 倍)且互相垂直(夹角 ≥ ~60°),
                # 挡掉 Micro QR 角块凑成的假 L
                if d2t > 4 * d2b or d2b > 4 * d2t:
                    continue
                dot = (tx - ax) * (cx - ax) + (ty - ay) * (cy - ay)
                if abs(dot) > 0.5 * (d2t * d2b) ** 0.5:
                    continue
                found.append((d2t + d2b, (ax, ay), (tx, ty), (cx, cy)))
        if found:
            seen.add((int(ax), int(ay)))
            # 每个锚点保留最多 6 个候选组合(按距离排序): 由 extract_all
            # 逐组合从原图重新矫正并判断, 直到某个组合识别成功
            found.sort(key=lambda t: t[0])
            for _, a, t_, b_ in found[:6]:
                out.append((a, t_, b_))
    return out


def _rotate_image(img, deg):
    """旋转图片(扩展画布, 白边填充), deg 为逆时针角度。"""
    h, w = img.shape[:2]
    M = cv2.getRotationMatrix2D((w / 2, h / 2), deg, 1.0)
    cos_a, sin_a = abs(M[0, 0]), abs(M[0, 1])
    w2 = int(h * sin_a + w * cos_a)
    h2 = int(h * cos_a + w * sin_a)
    M[0, 2] += w2 / 2 - w / 2
    M[1, 2] += h2 / 2 - h / 2
    return cv2.warpAffine(img, M, (w2, h2), flags=cv2.INTER_LINEAR,
                          borderValue=255)


def extract_all(gray, finders, mm_per_px, out_dir, diag_dir=None, progress=None):
    """配对字框 → 逐框透视转正(变形四边形→标准正方形) → 读条码 → 裁剪。

    所有条码解码成功的字框全部收录(每个字的编号与 Unicode 码点唯一
    对应), 不需要任何外部清单文件。
    progress(step, done, total): 可选进度回调, 每框各阶段完成后调用。

    返回 {"written": [hex...], "skipped": [...], "unknown": [...],
    "cells": [(四角 px)...], "marks": finders, "rect": 诊断拼图}。
    """
    os.makedirs(out_dir, exist_ok=True)
    diag = diag_dir or out_dir
    written, skipped, unknown = [], [], []
    cells = []
    F = layout.FINDER
    D = layout.WRITE + F
    r = RENDER_PX_MM
    S = int(round(layout.WRITE * r))             # 框内正方形边长(px)
    Dpx = int(round(D * r))                      # TL→TR 定位符中心距(px)
    F2p = int(round(F / 2 * r))                  # 定位符中心→框角(px)
    m_x = int(round((F + 1) * r))                # dst 左右边距(容纳定位符)
    m_y = int(round((layout.BAR_ROW + 2) * r))   # dst 上边距(容纳条码带)
    t_px = max(2, int(round(0.7 * r)))           # 交替环带宽(px)
    Wc = m_x + Dpx + F2p + 2 * r                 # 矫正画布宽(容纳定位符+黑点格)
    Hh = m_y + Dpx + F2p + 2 * r                 # 矫正画布高
    parts = []                                   # 诊断拼图(前 4 框)
    fail_vis = None                              # 首个失败框的诊断图

    pairs = _pair_cells(finders)
    # 横拿/倒拿: 按 90° 步进重试配对
    if not pairs:
        for extra in (90, 180, 270):
            g2 = _rotate_image(gray, extra)
            f2 = detect_marks(g2)
            p2 = _pair_cells(f2)
            if p2:
                gray, finders, pairs = g2, f2, p2
                break

    # 同一锚点的候选组合连续排列; 成功后跳过同锚点的剩余组合
    last_of = set()                     # 每个锚点最后一个组合的下标
    for i, p in enumerate(pairs):
        if i + 1 >= len(pairs) or pairs[i + 1][0] != p[0]:
            last_of.add(i)
    finished = set()                    # 已成功识别的锚点
    done = 0
    total = len(set(p[0] for p in pairs))
    for idx, (tl, tr, bl) in enumerate(pairs):
        if tl in finished:
            continue
        if idx == 0 or pairs[idx - 1][0] != tl:
            done += 1
            if progress:
                progress("识别字码", done, total)
        # ---- 第一遍: 3 点仿射, 本框定位符中心 → 标准位置 ----
        # (仿射在 3 点处精确: 上边严格水平、左边严格竖直)
        srcq = np.float32([tl, tr, bl])
        dstq = np.float32([[m_x, m_y], [m_x + Dpx, m_y], [m_x, m_y + Dpx]])
        M = cv2.getAffineTransform(srcq, dstq)
        Minv = cv2.invertAffineTransform(M)
        warp = cv2.warpAffine(gray, M, (Wc, Hh), flags=cv2.INTER_LINEAR,
                              borderValue=255)
        # ---- 转正后重新识别: 标准位置附近重检定位符 ----
        # 斜拍/旋转图上扫描线检测的中心有偏差; 转正后画面轴对齐,
        # 重检结果才是准的
        std = [(m_x, m_y), (m_x + Dpx, m_y), (m_x, m_y + Dpx)]
        refs = []
        for sx, sy in std:
            best = None
            for fx, fy, _k, _au in detect_marks(warp):
                d = np.hypot(fx - sx, fy - sy)
                if d < F2p and (best is None or d < best[0]):
                    best = (fx, fy)
            refs.append(best if best else (float(sx), float(sy)))
        # ---- 二次转正: 重检定位符 → 标准位置 ----
        M2 = cv2.getAffineTransform(np.float32(refs), np.float32(std))
        warp = cv2.warpAffine(warp, M2, (Wc, Hh), flags=cv2.INTER_LINEAR,
                              borderValue=255)
        # ---- 右下角小黑点: 仿射矫正图固定格内测暗像素质心 ----
        # 黑点中心 model = 灰框右下角 + (0.35, 0.35)mm;
        # 作为第 4 对应点构造透视, 完整纠正倾斜与近大远小(纸是平的)
        zy0, zx0 = m_y + S + F2p, m_x + S + F2p  # 黑点格左上(矫正图 px)
        zr = max(3, int(round(1.4 * r)))         # 黑点格边长(2 模块 = 1.4mm)

        def _dot_center(zw):
            """黑点格±zw(px)窗口内找紧凑小黑点(矫正图 px), 无则 None。

            黑点≈1 模块² 的孤立暗斑; 笔画穿过窗口会形成长条连通域
            (面积过大), 直接排除, 防止把笔画误认成黑点。"""
            y0r, y1r = max(0, zy0 - zw), min(Hh, zy0 + zr + zw)
            x0r, x1r = max(0, zx0 - zw), min(Wc, zx0 + zr + zw)
            region = warp[y0r:y1r, x0r:x1r]
            if not region.size:
                return None, []
            thr = 170                                # 灰框线 235 为白, 黑点为黑
            mask = (region < 170).astype(np.uint8)
            mask = cv2.erode(mask, np.ones((3, 3), np.uint8))  # 打断与虚线的粘连
            if not (0.005 <= mask.mean() <= 0.95):
                return None, []
            n, _lbl, stats, cents = cv2.connectedComponentsWithStats(mask)
            Hw, Ww = mask.shape
            mod2 = zr ** 2                             # 黑点面积≈(2模块)²
            bmax = int(round(2.5 * r))                 # 黑点包围盒≈1.4mm+抗锯齿
            blobs = []
            best = None
            for k in range(1, n):
                x_, y_, w_, h_, area = stats[k]
                blobs.append((x_, y_, w_, h_, area))
                if x_ == 0 or y_ == 0 or x_ + w_ >= Ww or y_ + h_ >= Hw:
                    continue                           # 触边=线条穿过窗口
                if w_ > bmax or h_ > bmax:
                    continue                           # 细长=环带虚线碎片
                if not (0.1 * mod2 <= area <= 2.5 * mod2):
                    continue                           # 太小=噪声, 太大=笔画
                cx, cy = cents[k][0] + x0r, cents[k][1] + y0r
                d = np.hypot(cx - (zx0 + zr / 2.0), cy - (zy0 + zr / 2.0))
                if d <= 2 * r and (best is None or d < best[0]):
                    best = (cx, cy)
            if best is None:
                return None, blobs
            return best, blobs

        # ---- 右下角小黑点: 模型格附近测暗像素质心 ----
        # 黑点中心 model = 灰框右下角 + (0.35, 0.35)mm, 作第 4 对应点;
        # 4 点透视完整纠正倾斜与近大远小(纸是平的)
        zy0, zx0 = m_y + S + F2p, m_x + S + F2p  # 黑点格左上(矫正图 px)
        zr = max(3, int(round(1.4 * r)))         # 黑点格边长(2 模块 = 1.4mm)
        c, dot_blobs = _dot_center(int(round(1.5 * r)))
        if c is None:
            c, dot_blobs = _dot_center(int(round(3.0 * r)))
        # ---- 黑点必须检出: 4 点透视才完整, 无黑点的配对不可信 ----
        if c is None:
            if idx in last_of:     # 仅记录锚点最后一个组合的失败
                skipped.append("黑点未检出@(%d,%d)" % (int(tl[0]), int(tl[1])))
                # 诊断图(二值化): 蓝框=裁剪区, 红框=黑点搜索范围
                vis = cv2.cvtColor(_otsu(warp), cv2.COLOR_GRAY2BGR)
                fxc, fyc = m_x + F2p, m_y + F2p
                cv2.rectangle(vis, (fxc, fyc), (fxc + S, fyc + S),
                              (255, 0, 0), 2)
                cv2.rectangle(vis, (zx0 - 24, zy0 - 24),
                              (zx0 + zr + 24, zy0 + zr + 24), (0, 0, 255), 2)
                if fail_vis is None:
                    fail_vis = vis
                cv2.imencode(".png", vis)[1].tofile(
                    os.path.join(diag, "诊断_失败框.png"))
            continue
        # ---- 4 点透视(黑点为第 4 对应点, 矫正图坐标系内完成) ----
        dstq = np.float32([[m_x, m_y], [m_x + Dpx, m_y],
                           [m_x + S + F2p + 2.8, m_y + S + F2p + 2.8],
                           [m_x, m_y + Dpx]])
        srcq = np.float32([std[0], std[1], c, std[2]])
        Hc = cv2.getPerspectiveTransform(srcq, dstq)
        warp = cv2.warpPerspective(warp, Hc, (Wc, Hh),
                                   flags=cv2.INTER_LINEAR,
                                   borderValue=255)
        # ---- 环校验(位置容错): 在模型环带 ±3mm 范围内滑动取样,
        # 只要某处存在黑白各半的虚线带即通过(兼容手绘/低分辨率) ----
        fx0 = m_x + F2p                          # 灰框左上(矫正图 px)
        fy0 = m_y + F2p
        bw3 = int(round(3.0 * r))                # 环带搜索余量 3mm
        bs = int(round(1.5 * r))                 # 框线吸附范围 1.5mm(防墨迹带偏)
        bh = max(2, int(round(0.5 * r)))         # 向框内侧的覆盖量

        def _prof(y0, y1, x0, x1, horiz):
            y0, y1 = max(0, y0), min(Hh, y1)
            x0, x1 = max(0, x0), min(Wc, x1)
            df = (_otsu(warp[y0:y1, x0:x1]) == 0)
            return (df.mean(axis=1), y0) if horiz else (df.mean(axis=0), x0)

        def _snap(y0p, prof, base):
            """滑动 t_px 线窗取最暗线: 返回(线中心偏移, 暗占比)。"""
            w = max(1, min(t_px, len(prof) - 1))
            if len(prof) < w:
                return 0.0, 0.0
            sm = np.convolve(prof, np.ones(w) / w, mode='valid')
            i = int(np.argmax(sm))
            return y0p + i + w / 2.0 - base, float(sm[i])

        prof, y0p = _prof(fy0 - bs, fy0 + bh, fx0, fx0 + S, True)
        o_top, f_top = _snap(y0p, prof, fy0)
        prof, y0p = _prof(fy0 + S - bh, fy0 + S + bs, fx0, fx0 + S, True)
        o_bot, f_bot = _snap(y0p, prof, fy0 + S)
        prof, x0p = _prof(fy0, fy0 + S, fx0 - bs, fx0 + bh, False)
        o_l, f_l = _snap(x0p, prof, fx0)
        prof, x0p = _prof(fy0, fy0 + S, fx0 + S - bh, fx0 + S + bs, False)
        o_r, f_r = _snap(x0p, prof, fx0 + S)
        # ---- 虚线节距校验("虚线判断"): 环带虚线的暗段数≈每边模块数的
        # 一半; 错误的角点组合会把多个框的内容挤进同一个框, 虚线密度
        # 明显偏高, 据此拒绝并尝试下一候选组合 ----
        n_mod = max(4, int(round(layout.WRITE / layout.MODULE)))
        exp_lo, exp_hi = n_mod / 4.0, n_mod * 0.75

        def _dark_runs(y0_, y1_, x0_, x1_, horiz):
            b = _otsu(warp[int(y0_):int(y1_), int(x0_):int(x1_)])
            if b.size == 0:
                return 0
            dark = (b == 0)
            line = dark.any(axis=0) if horiz else dark.any(axis=1)
            if not line.any():
                return 0
            return 1 + int(np.sum(line[1:] & ~line[:-1]))

        r_top = _dark_runs(fy0 + o_top - 1, fy0 + o_top + 1, fx0, fx0 + S, True)
        r_bot = _dark_runs(fy0 + S + o_bot - 1, fy0 + S + o_bot + 1,
                           fx0, fx0 + S, True)
        r_lft = _dark_runs(fy0, fy0 + S, fx0 + o_l - 1, fx0 + o_l + 1, False)
        r_rgt = _dark_runs(fy0, fy0 + S, fx0 + S + o_r - 1,
                           fx0 + S + o_r + 1, False)
        if not all(exp_lo <= k <= exp_hi for k in (r_top, r_bot, r_lft, r_rgt)):
            if idx in last_of:
                skipped.append("虚线节距异常@(%d,%d)" % (int(tl[0]), int(tl[1])))
                if fail_vis is None:
                    fail_vis = cv2.cvtColor(_otsu(warp), cv2.COLOR_GRAY2BGR)
            continue
        # 吸附到环带内缘(线中心 + 半窗): 裁剪贴交替环内边缘, 虚线不进字形区
        o_top += t_px / 2.0
        o_bot -= t_px / 2.0
        o_l += t_px / 2.0
        o_r -= t_px / 2.0
        fracs = [round(x, 2) for x in (f_top, f_l, f_r, f_bot)]
        edges = (
                (fx0, fy0 - bw3, fx0 + S, fy0 + bh),                     # 上
                (fx0 - bw3, fy0, fx0 + bh, fy0 + S),                     # 左
                (fx0 + S - bh, fy0, fx0 + S + bw3, fy0 + S),             # 右
                (fx0, fy0 + S - bh, fx0 + S, fy0 + S + bw3))             # 下
        bad = any(not (0.05 <= f <= 0.95) for f in (f_top, f_l, f_r, f_bot))
        if bad:
            if idx in last_of:     # 仅记录锚点最后一个组合的失败
                skipped.append("交替环缺失(框位置错误)@(%d,%d)"
                               % (int(tl[0]), int(tl[1])))
                # 诊断图(二值化): 蓝框=裁剪区, 绿边=环带通过, 红边=环带异常
                vis = cv2.cvtColor(_otsu(warp), cv2.COLOR_GRAY2BGR)
                cv2.rectangle(vis, (fx0, fy0), (fx0 + S, fy0 + S), (255, 0, 0), 2)
                for (bx0, by0, bx1, by1), fr in zip(edges, fracs):
                    color = (0, 255, 0) if 0.05 <= fr <= 0.95 else (0, 0, 255)
                    cv2.rectangle(vis, (bx0, by0), (bx1, by1), color, 1)
                if fail_vis is None:
                    fail_vis = vis
                cv2.imencode(".png", vis)[1].tofile(
                    os.path.join(diag, "诊断_失败框.png"))
            continue
        # ---- 字形: 吸附后的灰框内区域, 统一缩放到标准尺寸 ----
        top = int(round(fy0 + o_top)); bot = int(round(fy0 + S + o_bot))
        lft = int(round(fx0 + o_l)); rgt = int(round(fx0 + S + o_r))
        glyph = warp[top:bot, lft:rgt]
        if glyph.size == 0:
            continue
        if glyph.shape != (S, S):
            glyph = cv2.resize(glyph, (S, S),
                               interpolation=cv2.INTER_AREA)
        bw = _otsu(glyph)
        # 清除边缘黑边残留: warp 采样行/列与环格交界的插值伪影
        bw[0, :] = bw[-1, :] = 255
        bw[:, 0] = bw[:, -1] = 255
        # 空白判定用去边带后的内部墨量(边缘虚线残留不计入)
        inner = bw[4:S - 4, 4:S - 4]
        if (inner == 0).mean() < 0.0015:  # 空白字框(几何已正确)不再换组合
            finished.add(tl)
            if os.environ.get("HF_DEBUG"):
                print("BLANK(%d,%d) dark=%.4f off=(%.1f,%.1f,%.1f,%.1f) "
                      "fracs=%s" % (int(tl[0]), int(tl[1]), (bw == 0).mean(),
                                    o_top, o_l, o_r, o_bot, fracs))
            continue
        # 清除触边(含边缘 2px 内)的小面积连通域: 环带虚线从裁剪边缘
        # 进入的残留; 大面积笔迹(如贴边的圆斑)保留
        mask = (bw == 0).astype(np.uint8)
        n, lbl, stats, _ = cv2.connectedComponentsWithStats(mask)
        m = 2
        cap = 0.08 * S * S
        for k in range(1, n):
            x_, y_, w_, h_, area = stats[k]
            if (x_ <= m or y_ <= m
                    or x_ + w_ >= S - m or y_ + h_ >= S - m) and area <= cap:
                bw[lbl == k] = 255
        # ---- 条码带: 吸附后的框顶上方标记行直接读取(Micro QR 居中),
        #      保留小幅位置容错 ----
        btop0 = top - int(round(layout.BAR_ROW * r)) + 1
        bbot0 = top - int(round(1.0 * r))
        brgt = rgt
        hexname = None
        tried = []
        for dy in (0, 8, -8, 16, -16):
            y0b, y1b = btop0 + dy, bbot0 + dy
            if y0b < 0 or y1b > Hh:
                continue
            for dx in (0, -8, 8):
                x0b, x1b = lft + dx, brgt + dx
                if x0b < 0 or x1b > Wc:
                    continue
                tried.append((x0b, y0b, x1b, y1b))
                hexname = read_barcode_band(warp[y0b:y1b, x0b:x1b])
                if hexname:
                    break
            if hexname:
                break
        if not hexname:
            if idx in last_of:     # 仅记录锚点最后一个组合的失败
                unknown.append("条码无效@(%d,%d)" % (int(tl[0]), int(tl[1])))
                # 诊断图(二值化): 蓝框=裁剪区, 红框=条码带尝试位置
                vis = cv2.cvtColor(_otsu(warp), cv2.COLOR_GRAY2BGR)
                cv2.rectangle(vis, (lft, top), (rgt, bot), (255, 0, 0), 2)
                for x0b, y0b, x1b, y1b in tried:
                    cv2.rectangle(vis, (x0b, y0b), (x1b, y1b), (0, 0, 255), 1)
                if fail_vis is None:
                    fail_vis = vis
                cv2.imencode(".png", vis)[1].tofile(
                    os.path.join(diag, "诊断_失败框.png"))
            continue
        if hexname in written:      # 同码点只收第一个(防假框撞码覆盖)
            finished.add(tl)        # 该框真实存在且已收录
            continue
        if progress:
            progress("裁剪", done, total)
        cv2.imencode(".png", bw)[1].tofile(
            os.path.join(out_dir, hexname + ".png"))
        written.append(hexname)
        finished.add(tl)            # 成功: 跳过同锚点剩余候选组合
        if progress:
            progress("保存", done, total)
        # 记录灰框四角(源图 px): 最终框角经 Hc⁻¹、M2⁻¹、Minv 合成映射回源图
        Hinv = np.linalg.inv(Hc)
        M2h = np.eye(3, dtype=np.float64)
        M2h[:2] = M2
        Minh = np.eye(3, dtype=np.float64)
        Minh[:2] = Minv
        Mtotal = Minh @ M2h @ Hinv
        corners_d = np.float32([[fx0, fy0, 1.0], [fx0 + S, fy0, 1.0],
                                [fx0 + S, fy0 + S, 1.0], [fx0, fy0 + S, 1.0]])
        ck = corners_d @ Mtotal.T
        cells.append((ck[:, :2] / ck[:, 2:3]).tolist())
        # ---- 诊断标注: 绿圈=定位符, 蓝框=字框 ----
        vis = cv2.cvtColor(warp, cv2.COLOR_GRAY2BGR)
        cv2.rectangle(vis, (fx0, fy0), (fx0 + S, fy0 + S), (255, 0, 0), 2)
        for qx, qy in std:
            cv2.circle(vis, (int(qx), int(qy)), 12, (0, 255, 0), 2)
        parts.append(vis)

    # 诊断拼图: 前 4 框纵向拼合; 全部失败时用失败框诊断图
    rect = None
    if parts:
        rect = parts[0] if len(parts) == 1 else np.vstack(parts[:4])
    if rect is None and fail_vis is not None:
        rect = fail_vis
    if unknown:
        print("[extract]", "; ".join(unknown))
    return {"written": written, "skipped": skipped, "unknown": unknown,
            "cells": cells, "marks": finders, "rect": rect}
