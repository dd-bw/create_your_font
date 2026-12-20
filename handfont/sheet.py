# -*- coding: utf-8 -*-
"""练习纸 PDF 生成(reportlab)。

每个字框的布局(从上到下):
  - 顶部左侧: Unicode 十六进制条码带(裁切时交叉校验);
  - 条码带右侧: 该字符的黑色小样字(告诉你这个框写哪个字),
    写字区中央保持纯白, 避免扫描后中心留印记;
  - 四角: QR 式 7 模块定位符(黑白黑黑黑黑白), 小巧省墨且抗误判;
  - 框与框之间留 GAP 空隙, 互不重合。
整页除定位符/条码/字符标签外均为白色, 大幅节省墨水。
同步输出 mapping.json: 页码、框坐标(mm)、Unicode 编码。
输出目录固定为脚本/exe 所在目录的 output/ 下(sys.frozen 判断)。
"""
import json
import os
import sys

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

from .chars import group_pages

# ---- 布局常量( 供 imaging/extract 复用, 单位 mm ) ----
PAGE_W, PAGE_H = A4                      # pt
WRITE = 20                               # 写字区边长 mm(2cm, 四角标志之间)
GAP = 11                                 # 框间空隙 mm(容纳两侧伸入的角标记)
MODULE = 0.7                             # QR 定位符单模块边长 mm
FINDER_MODULES = 7                       # QR 式定位符: 黑白黑黑黑黑白
FINDER = MODULE * FINDER_MODULES         # 4.9 mm(与条码同高, 低分辨率不失真)
QR_SIZE = 10.5                           # Micro QR 边长 mm(17 模块, 不超字框宽)
QR_X = (WRITE - QR_SIZE) / 2             # 标记行内水平居中
BAR_ROW = 12                             # 写字区上方标记行的总高 mm
CHAR_H = 5                               # 条码右侧字符标签高 mm(小, 不碰条码/写字区)
PITCH_W = WRITE + GAP                    # 相邻字框横向间距 mm
PITCH_H = WRITE + GAP + BAR_ROW          # 相邻字框纵向间距 mm
ROWS, COLS = 7, 6                        # 每页 7 行 6 列(42 框, 页边距收紧到几何极限)
# 网格总跨度
GRID_W = COLS * PITCH_W - GAP            # 175 mm
GRID_H = ROWS * PITCH_H - GAP            # 290 mm(顶=QR 上缘, 底=末行环带下缘)
MARGIN_X = 10                            # 左墨迹边距 ≈5mm(右侧留 ~20mm)
MARGIN_Y = 1.2                           # 垂直居中: 上下墨迹边距各 ≈2.4mm

_PAPER_FONT = None


def output_dir():
    """输出目录: exe/脚本所在目录的 output/(便携友好)。"""
    base = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) \
        else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    d = os.path.join(base, "output")
    os.makedirs(d, exist_ok=True)
    return d


def _sample_font():
    """注册一个系统中文字体用于画条码右侧的字符标签(找不到就不画)。"""
    global _PAPER_FONT
    if _PAPER_FONT is not None:
        return _PAPER_FONT
    candidates = [
        r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simsun.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/System/Library/Fonts/PingFang.ttc",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                pdfmetrics.registerFont(TTFont("HandFontSample", path))
                _PAPER_FONT = "HandFontSample"
                return _PAPER_FONT
            except Exception:
                pass
    _PAPER_FONT = ""
    return _PAPER_FONT


def qr_matrix(cp):
    """4 位 hex → Micro QR 模块矩阵(numpy 0/255, 含静区)。

    使用现成的离线条形码库 zxing-cpp 生成(Micro QR, 17×17),
    读取端用同一库的 read_barcodes 直接解码。
    """
    import zxingcpp
    from zxingcpp import BarcodeFormat
    import numpy as np
    img = zxingcpp.create_barcode(format(cp, "04X"),
                                  BarcodeFormat.MicroQRCode).to_image()
    return (np.asarray(img) < 128)


def draw_qr(c, x_mm, y_top_mm, cp):
    """在 (x_mm, y_top_mm)(标记行左上角, mm, y 向下)画 Micro QR 码。

    注意: reportlab 坐标 y 向上, 内部已做换算。
    """
    mods = qr_matrix(cp)
    n = len(mods)
    mw = QR_SIZE / n
    c.setFillColorRGB(0, 0, 0)
    for yy in range(n):
        xx = 0
        while xx < n:
            if mods[yy][xx]:
                j = xx
                while j < n and mods[yy][j]:
                    j += 1
                c.rect((x_mm + xx * mw) * mm,
                       (PAGE_H / mm - (y_top_mm + (yy + 1) * mw)) * mm,
                       (j - xx) * mw * mm, mw * mm, stroke=0, fill=1)
                xx = j
            else:
                xx += 1


def draw_finder(c, x, y):
    """在 (x,y)(reportlab 坐标, y 向上为正) 画 QR 式 7 模块定位符。

    结构: 7x7 黑色外框 → 5x5 白环 → 3x3 黑色中心,
    一维剖面即 黑白黑黑黑黑白, 与 QR 寻像图形一致, 抗误判。
    注意: x/y 传入前已转为 pt, 模块尺寸必须乘 mm 转 pt。
    """
    s = MODULE * mm                          # 单模块边长(pt)
    # 外圈 7x7 黑
    c.setFillColorRGB(0, 0, 0)
    c.rect(x, y, 7 * s, 7 * s, stroke=0, fill=1)
    # 白环 5x5(镂空出 1 模块边)
    c.setFillColorRGB(1, 1, 1)
    c.rect(x + s, y + s, 5 * s, 5 * s, stroke=0, fill=1)
    # 黑色 3x3 中心
    c.setFillColorRGB(0, 0, 0)
    c.rect(x + 2 * s, y + 2 * s, 3 * s, 3 * s, stroke=0, fill=1)


def generate_pdf(chars, pdf_path, mapping_path):
    """生成练习纸 PDF + mapping.json。返回页数。

    所有格位都画定位符(含空框), 保证页面四角永远有定位锚点;
    mapping 只记录有字符的框。
    """
    pages = group_pages(chars, ROWS, COLS)
    c = canvas.Canvas(pdf_path, pagesize=A4)
    mapping = {"paper": "A4", "rows": ROWS, "cols": COLS,
               "write_mm": WRITE, "pitch_w_mm": PITCH_W,
               "pitch_h_mm": PITCH_H, "bar_row_mm": BAR_ROW,
               "finder_mm": FINDER, "pages": []}
    font = _sample_font()

    npages = max(1, len(pages))
    for pno in range(npages):
        page_chars = pages[pno] if pno < len(pages) else []
        boxes = []
        for idx in range(ROWS * COLS):
            row, col = divmod(idx, COLS)
            # 没有字的地方不留字框: 空格位什么都不画
            ch = page_chars[idx] if idx < len(page_chars) else None
            if not ch:
                continue
            # 写字区(四角标志之间的正方形)左上角, 页面左上角为原点, 单位 mm
            x0 = MARGIN_X + col * PITCH_W
            y0 = MARGIN_Y + row * PITCH_H + BAR_ROW
            # reportlab 坐标系: 原点在左下, y 向上
            rl_x = x0 * mm
            rl_y = (PAGE_H / mm - y0 - WRITE) * mm
            # 1) 四角定位: 左上/右上/左下为 QR 式定位符(灰框外斜角),
            #    右下仅一枚小黑点(1 模块, 灰框外右下斜角);
            #    rl_y 是 reportlab 底边坐标(矩形向上生长),
            #    dy=-FINDER 在灰框下方、dy=WRITE 在灰框上方
            for dx, dy in ((-FINDER, WRITE), (WRITE, WRITE),
                           (-FINDER, -FINDER)):
                draw_finder(c, rl_x + dx * mm, rl_y + dy * mm)
            # 1b) 灰框外一圈 1 模块宽的黑白交替格(QR timing 风格):
            #     单格宽度 = 定位符一个模块, 绕写字区域一周
            t = MODULE * mm
            x1 = rl_x + WRITE * mm
            y1 = rl_y + WRITE * mm
            n = int(round(WRITE / MODULE))
            c.setFillColorRGB(0, 0, 0)
            for k in range(n):
                if k % 2 == 0:
                    c.rect(rl_x + k * t, y1, t, t, stroke=0, fill=1)
                    c.rect(rl_x + k * t, rl_y - t, t, t, stroke=0, fill=1)
                    c.rect(rl_x - t, rl_y + k * t, t, t, stroke=0, fill=1)
                    c.rect(x1, rl_y + k * t, t, t, stroke=0, fill=1)
            # 右下角小黑点(2 模块 = 1.4mm, 灰框外右下斜角, 不进入写字区):
            # 加大到 2 模块, 屏幕预览/拍照后仍清晰可检
            c.rect(x1, rl_y - 2 * t, 2 * t, 2 * t, stroke=0, fill=1)
            # 1b) 写字区极浅灰细边框, 打印后便于看清边界:
            #     灰度 0.92(≈235) 高于二值化阈值, 扫描后按空白过滤,
            #     且裁切区向内收缩 6mm, 边框像素不会进入字形图。
            c.setLineWidth(0.3)
            c.setStrokeColorRGB(0.92, 0.92, 0.92)
            c.rect(rl_x, rl_y, WRITE * mm, WRITE * mm, stroke=1, fill=0)
            cp = ord(ch)
            # 2) 写字区上方的标记行: Micro QR 码(现成离线条码,
            #    低分辨率照片可读), 水平居中于字框宽度内;
            #    写字区内部保持纯白
            draw_qr(c, x0 + QR_X, y0 - BAR_ROW, cp)
            if font:
                c.setFont(font, CHAR_H * mm)
                c.setFillColorRGB(0, 0, 0)
                # 字符标签放在码右侧空带内并抬高基线(字身占
                # y[-8.5, -3.6]mm): 与 TL/TR 定位符(y[-2.45, +2.45])、
                # 环带(y[-0.7, 0])和 Micro QR(x[QR_X, QR_X+QR_SIZE])均不重叠
                c.drawString((x0 + QR_X + QR_SIZE + 0.4) * mm,
                             (PAGE_H / mm - (y0 - 3.6)) * mm, ch)
            boxes.append({"cp": cp, "char": ch, "hex": format(cp, "04X"),
                          "x_mm": round(x0, 2), "y_mm": round(y0, 2),
                          "w_mm": WRITE, "h_mm": WRITE})
        mapping["pages"].append({"page": pno + 1, "boxes": boxes})
        c.showPage()
    c.save()

    with open(mapping_path, "w", encoding="utf-8") as f:
        json.dump(mapping, f, ensure_ascii=False, indent=1)
    return npages


def write_mapping(chars, mapping_path):
    """按字符清单重建 mapping.json(不生成 PDF)。

    用于 cut/ 字形被手动增删后, 让字框清单与字库保持同步。
    返回页数。
    """
    pages = group_pages(chars, ROWS, COLS)
    mapping = {"paper": "A4", "rows": ROWS, "cols": COLS,
               "write_mm": WRITE, "pitch_w_mm": PITCH_W,
               "pitch_h_mm": PITCH_H, "bar_row_mm": BAR_ROW,
               "finder_mm": FINDER, "pages": []}
    for pno, page_chars in enumerate(pages):
        boxes = []
        for idx, ch in enumerate(page_chars):
            if not ch:
                continue
            row, col = divmod(idx, COLS)
            boxes.append({"cp": ord(ch), "char": ch,
                          "hex": format(ord(ch), "04X"),
                          "x_mm": round(MARGIN_X + col * PITCH_W, 2),
                          "y_mm": round(MARGIN_Y + row * PITCH_H + BAR_ROW, 2),
                          "w_mm": WRITE, "h_mm": WRITE})
        mapping["pages"].append({"page": pno + 1, "boxes": boxes})
    with open(mapping_path, "w", encoding="utf-8") as f:
        json.dump(mapping, f, ensure_ascii=False, indent=1)
    return len(pages)


if __name__ == "__main__":
    from .chars import parse_chars
    chars = parse_chars("U+4E00-U+4E0B 你好世界")
    out = output_dir()
    n = generate_pdf(chars, os.path.join(out, "sheet.pdf"),
                     os.path.join(out, "mapping.json"))
    print("pages:", n, "→", out)
