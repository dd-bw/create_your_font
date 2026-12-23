# -*- coding: utf-8 -*-
"""HandFont GUI 入口(tkinter)。

流程: 字符清单 → 生成练习纸 → 打印手写 → 上传/摄像头/屏幕采集
     → 自动识别(矫正+裁切, 无需单独按钮) → 预览面板(可删除重写)
     → 矢量化 → 打包 TTF → 验证。
裁切结果以 code_point 命名(如 4F60.png), 后扫描的同字自动覆盖旧图。
所有输出固定在程序目录的 output/ 下(打包 exe 后同样如此)。
"""
import numpy as np
import os
import shutil
import sys
import threading
import time

import tkinter as tk
import tkinter.ttk as ttk
from tkinter import filedialog, messagebox, scrolledtext, simpledialog

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from handfont import sheet, imaging, extract, vector, build_ttf, verify
from handfont import capture, preview, ttfimport
from handfont import projects

try:                                        # 可选: 拖拽上传
    from tkinterdnd2 import DND_FILES, TkinterDnD
    ROOT = TkinterDnD.Tk()
    HAS_DND = True
except Exception:
    ROOT = tk.Tk()
    HAS_DND = False

PROJECTS_ROOT = sheet.output_dir()          # 项目根: exe/脚本目录下的 output/
MARKER_PATH = os.path.join(sheet.app_dir(), "_last_project.txt")
OUT = PROJECTS_ROOT                         # 当前项目目录(启动时 set_project 修正)
CUT_DIR = os.path.join(OUT, "cut")
TTF_PATH = os.path.join(OUT, "MyFont.ttf")

_state = {"chars": [], "images": [], "thumbs": []}
_wins = {}                                  # 工具窗口单例: 名字 → Toplevel


def _focus_or_none(name):
    """已存在的工具窗口就聚焦它而不是再开一个; 返回是否已聚焦。"""
    w = _wins.get(name)
    if w is None:
        return False
    try:
        if w.winfo_exists():
            w.deiconify()
            w.lift()
            w.focus_force()
            return True
    except Exception:
        pass
    del _wins[name]
    return False

# 缩略图优先用 Pillow 缩放(质量好), 没有就用 tkinter 原生 PNG 降采样
try:
    from PIL import Image, ImageTk
    HAS_PIL = True
except Exception:
    HAS_PIL = False


def log(msg):
    txt.configure(state="normal")
    txt.insert("end", msg + "\n")
    txt.see("end")
    txt.configure(state="disabled")


def ui_log(msg):
    """线程安全的日志输出(工作线程经 ROOT.after 回主线程)。"""
    try:
        ROOT.after(0, lambda: log(msg))
    except Exception:
        pass


class _ProgressWin:
    """识别进度小窗: 文件/页信息 + 进度条 + 当前步骤。

    所有 UI 更新经 win.after 回主线程, 方法可安全地在工作线程中调用。
    """

    def __init__(self, title, total):
        self.win = tk.Toplevel(ROOT)
        self.win.title("识别进度")
        self.win.attributes("-topmost", True)
        self.win.geometry("430x110")
        tk.Label(self.win, text=title, wraplength=390, justify="left",
                 anchor="w").pack(fill="x", padx=10, pady=(10, 4))
        self.bar = ttk.Progressbar(self.win, maximum=max(total, 1), value=0)
        self.bar.pack(fill="x", padx=10)
        self.step = tk.Label(self.win, text="读取/识别角点…", anchor="w")
        self.step.pack(fill="x", padx=10, pady=4)

    def _ui(self, fn):
        try:
            self.win.after(0, fn)
        except Exception:
            pass

    def set_bar(self, done):
        self._ui(lambda: self.bar.configure(value=done))

    def set_step(self, text):
        self._ui(lambda: self.step.configure(text=text))

    def close(self):
        self._ui(lambda: self.win.destroy())


# ---------------- 诊断弹窗 ----------------
def show_diagnosis(r):
    """弹窗: 显示与磁盘上诊断图片一致的内容, 并列出条码失败等原因。"""
    import cv2
    rect = r.get("rect")
    diag_png = os.path.join(OUT, "诊断.png")
    if rect is None:
        # 全部失败时 extract 只存了失败框诊断图, 直接显示它
        alt = os.path.join(OUT, "诊断_失败框.png")
        if not os.path.exists(alt):
            return
        diag_png = alt
    else:
        img = rect if rect.ndim == 3 else cv2.cvtColor(rect,
                                                       cv2.COLOR_GRAY2BGR)
        cv2.imencode(".png", img)[1].tofile(diag_png)
    lines = ["矫正后画面: 检出定位符 %d 个, 字框 %d 个"
             % (len(r.get("marks", [])), len(r.get("cells", [])))]
    if r["unknown"]:
        lines.append("条码问题: " + "; ".join(r["unknown"][:4]))
    if r["skipped"]:
        lines.append("跳过: " + "; ".join(r["skipped"][:4]))
    lines.append("绿圈=检出的定位符, 蓝框=配对的字框")

    top = tk.Toplevel(ROOT)
    top.title("识别诊断")
    tk.Label(top, text="\n".join(lines), justify="left", anchor="w").pack(
        fill="x", padx=6, pady=4)
    canvas = tk.Canvas(top, width=470, height=650, bg="white")
    canvas.pack(fill="both", expand=True)
    if HAS_PIL:
        from PIL import Image
        im = Image.open(diag_png)
        im.thumbnail((460, 640))
        ph = ImageTk.PhotoImage(im)
        canvas.create_image(0, 0, image=ph, anchor="nw")
    else:
        ph = tk.PhotoImage(file=diag_png)
        ph = ph.subsample(max(1, ph.width() // 470))
        canvas.create_image(0, 0, image=ph, anchor="nw")
    # 引用必须挂在窗口上: 放进 _state["thumbs"] 会被随后的
    # refresh_previews 清空, PhotoImage 被 GC 后画布就变一片空白
    top._diag_img = ph


# ---------------- 自动识别 ----------------
def process_image(path, progress=None):
    """识别单张图: 矫正→裁切→保存(阻塞调用, 可在工作线程中执行)。

    progress(step, done, total): 可选进度回调(工作线程里调用)。
    日志与预览刷新经 ROOT.after 回主线程。
    """
    try:
        gray, finders, mmpp = imaging.preprocess(path)
        if progress:
            progress("读取/识别角点", len(finders), len(finders))
        r = extract.extract_all(gray, finders, mmpp, CUT_DIR, OUT,
                                progress=progress)
        # 黑点未检出 = 空位上的假角点组合被防御性拦截, 属正常现象不提示;
        # 只有真实失败(条码无效/环缺失等)才报告
        real = [s for s in r["skipped"] if not s.startswith("黑点未检出")]
        msg = "识别 %s: 定位标记 %d 个 → 识别出 %d 个字框; 写入 %d 个字" % (
            os.path.basename(path), len(r["marks"]), len(r["cells"]),
            len(r["written"]))
        if real:
            msg += "; 跳过 %d 个" % len(real)
        ui_log(msg)
        if r["unknown"]:
            ui_log("提示: " + "; ".join(r["unknown"][:3]))
        if real:
            ui_log("跳过: " + "; ".join(real[:3]))
        if r["cells"] == 0:
            ui_log("未检测到字框: 请确认拍摄的是最新版练习纸, "
                   "且至少一个完整字框(左上/右上/左下定位标记)在画面内。")
        if not r["written"]:
            ROOT.after(0, lambda: show_diagnosis(r))
    except Exception as e:
        ui_log("识别失败 %s: %s" % (os.path.basename(path), e))
    ROOT.after(0, refresh_previews)


_proc_thread = None


def process_image_async(paths):
    """后台线程识别若干张图 + 进度小窗(不冻结主窗口)。"""
    global _proc_thread
    if _proc_thread and _proc_thread.is_alive():
        ui_log("正在处理中, 请等待当前任务完成")
        return
    paths = list(paths)
    if not paths:
        return
    mm = int(WRITE_CM.get()) * 10
    sheet.apply_layout(mm)                  # 需与打印的练习纸一致
    title = "识别 %s" % os.path.basename(paths[0])
    if len(paths) > 1:
        title += " (共 %d 张)" % len(paths)
    pw = _ProgressWin(title, len(paths))

    def work():
        for i, p in enumerate(paths):
            def cb(step, done, cell_total, _i=i, _t=len(paths)):
                pw.set_step("第%d/%d张  %s %d/%d" % (_i + 1, _t, step,
                                                     done, cell_total))
            process_image(p, cb)
            pw.set_bar(i + 1)
        pw.close()

    _proc_thread = threading.Thread(target=work, daemon=True)
    _proc_thread.start()


def add_image(path):
    log("已添加图片: " + os.path.basename(path))
    process_image_async([path])             # 识别到直接执行, 不用单独按钮


def load_pdf_async(path):
    """后台逐页识别 PDF: 每页渲染 → 识别, 进度条按页数计(一页一个单位)。"""
    global _proc_thread
    if _proc_thread and _proc_thread.is_alive():
        ui_log("正在处理中, 请等待当前任务完成")
        return
    try:
        import fitz
        doc = fitz.open(path)
    except Exception as e:
        ui_log("PDF 打开失败: %s" % e)
        return
    total = len(doc)
    mm = int(WRITE_CM.get()) * 10
    sheet.apply_layout(mm)
    pw = _ProgressWin("识别 %s (%d 页)" % (os.path.basename(path), total),
                      total)
    png = os.path.join(OUT, "pdf_page.png")   # 固定文件名覆写

    def work():
        import cv2
        for i in range(total):
            pix = doc[i].get_pixmap(dpi=300)
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
                pix.height, pix.width, pix.n)
            cv2.imencode(".png", arr)[1].tofile(png)

            def cb(step, done, cell_total, _i=i, _t=total):
                pw.set_step("第%d/%d页  %s %d/%d" % (_i + 1, _t, step,
                                                     done, cell_total))
            process_image(png, cb)
            pw.set_bar(i + 1)
        doc.close()
        pw.close()

    _proc_thread = threading.Thread(target=work, daemon=True)
    _proc_thread.start()


def pick_images():
    paths = filedialog.askopenfilenames(
        title="选择扫描件/照片/PDF/TXT",
        filetypes=[("可识别文件", "*.png *.jpg *.jpeg *.bmp *.pdf *.txt"),
                   ("全部", "*.*")])
    img_paths = []
    for p in paths:
        ext = os.path.splitext(p)[1].lower()
        if ext == ".pdf":
            load_pdf_async(p)
        elif ext == ".txt":
            load_txt_file(p)
        else:
            img_paths.append(p)
    if img_paths:
        process_image_async(img_paths)


def cam_capture():
    """打开摄像头, 对准字框拍平, 空格拍照, 识别到直接执行。"""
    try:
        p = capture.capture_camera(OUT)
        if p:
            process_image_async([p])
    except Exception as e:
        messagebox.showerror("HandFont", str(e))


def screen_capture():
    """屏幕连续识别: 实时预览框选区域, 空格=识别一次, Esc=退出。"""
    if _focus_or_none("live"):
        return
    try:
        p = capture.live_screen(
            OUT, parent=ROOT,
            on_capture=lambda p: process_image_async([p]),
            register=lambda w: _wins.__setitem__("live", w))
    except Exception as e:
        messagebox.showerror("HandFont", str(e))


def import_ttf():
    """导入现成 TTF: 字体里的字形渲染后叠加进字库(不覆盖手写)。"""
    from tkinter import filedialog
    path = filedialog.askopenfilename(
        title="选择要叠加的 TTF", filetypes=[("字体文件", "*.ttf *.otf")])
    if not path:
        return
    try:
        added, skipped = ttfimport.import_ttf_glyphs(path, CUT_DIR)
        log("导入 TTF: 新增 %d 字, 跳过已有手写 %d 字" % (added, skipped))
        refresh_previews()
    except Exception as e:
        log("导入失败: %s" % e)


def on_drop(event):
    for p in ROOT.tk.splitlist(event.data):
        p = p.strip("{}")
        if not os.path.isfile(p):
            continue
        ext = os.path.splitext(p)[1].lower()
        if ext == ".pdf":
            load_pdf_async(p)
        elif ext == ".txt":
            load_txt_file(p)
        else:
            add_image(p)


# ---------------- 预览面板 ----------------
def delete_glyph(hexname):
    """删除某字的裁切图, 该字可重新手写覆盖。"""
    p = os.path.join(CUT_DIR, hexname + ".png")
    if os.path.exists(p):
        os.remove(p)
        log("已删除 %s, 可重写后重新采集" % hexname)
    refresh_previews()


def update_mtime_label():
    """刷新项目条右侧的最后修改时间(取当前项目目录里最新 mtime)。"""
    latest = 0
    for base, _dirs, files in os.walk(OUT):
        for f in files:
            try:
                latest = max(latest, os.path.getmtime(os.path.join(base, f)))
            except OSError:
                pass
    if latest:
        lbl_mtime.configure(text=time.strftime(
            "%Y-%m-%d %H:%M:%S", time.localtime(latest)))


def refresh_previews():
    """重建字形预览: 每个已裁切字显示 缩略图+字符+删除按钮。"""
    for w in prev_inner.winfo_children():
        w.destroy()
    _state["thumbs"] = []
    if not os.path.isdir(CUT_DIR):
        return
    hexnames = sorted(f for f in os.listdir(CUT_DIR)
                      if f.lower().endswith(".png")
                      and len(os.path.splitext(f)[0]) == 4
                      and all(c in "0123456789ABCDEFabcdef"
                              for c in os.path.splitext(f)[0]))
    for hexname in hexnames[:20]:          # 只显示前 20 个, 总数在状态栏看全
        cell = tk.Frame(prev_inner, bd=1, relief="solid")
        cell.pack(side="left", padx=2, pady=2)
        p = os.path.join(CUT_DIR, hexname)
        try:
            if HAS_PIL:
                im = Image.open(p)
                im.thumbnail((72, 72))
                ph = ImageTk.PhotoImage(im)
            else:
                ph = tk.PhotoImage(file=p)
                ph = ph.subsample(max(1, ph.width() // 72))
            tk.Label(cell, image=ph).pack()
            _state["thumbs"].append(ph)      # 防止被 GC
        except Exception:
            tk.Label(cell, text="?", width=10, height=4).pack()
        # 标签: 文件名即 Unicode 码点(hex)
        ch = chr(int(hexname[:4], 16))
        tk.Label(cell, text=ch + "\n" + hexname,
                 font=("Segoe UI", 8)).pack()
        tk.Button(cell, text="✕", font=("Segoe UI", 7), padx=2,
                  command=lambda h=hexname: delete_glyph(h)).pack()
    # 列表只显示前 20 个, 总数在状态栏看全
    hidden = len(hexnames) - 20
    if hidden > 0:
        tk.Label(prev_inner, text="…还有 %d 字" % hidden,
                 font=("Segoe UI", 9)).pack(side="left", padx=6)
    cnt.configure(text="已裁切 %d 字" % len(hexnames))
    update_mtime_label()
    prev_canvas.update_idletasks()
    prev_canvas.configure(scrollregion=prev_canvas.bbox("all"))


# ---------------- 字体项目 ----------------
def set_project(name):
    """切换当前字体项目: 更新路径全局、右上角按钮文字并刷新预览。"""
    global OUT, CUT_DIR, TTF_PATH
    _state["project"] = name
    OUT = os.path.join(PROJECTS_ROOT, name)
    CUT_DIR = os.path.join(OUT, "cut")
    TTF_PATH = os.path.join(OUT, "MyFont.ttf")
    projects.ensure_dirs(PROJECTS_ROOT, name)
    projects.save_current(MARKER_PATH, name)
    btn_project.configure(text=name)
    refresh_previews()


def open_projects():
    """字体项目管理弹窗: 模态(禁止操作主窗口), 始终在主窗口上方。

    项目清单现场扫描 output/ 的一级子目录得到, 因此把别处的项目
    文件夹直接粘贴进 output/ 也能被识别导入。
    """
    top = tk.Toplevel(ROOT)
    top.title("字体项目")
    top.transient(ROOT)
    top.attributes("-topmost", True)
    top.grab_set()
    top.geometry("380x440")
    cur_lbl = tk.Label(top, anchor="w", justify="left")
    cur_lbl.pack(fill="x", padx=10, pady=(10, 2))
    frm = tk.Frame(top)
    frm.pack(fill="both", expand=True, padx=10)
    lb = tk.Listbox(frm)
    sb = tk.Scrollbar(frm, command=lb.yview)
    lb.configure(yscrollcommand=sb.set)
    sb.pack(side="right", fill="y")
    lb.pack(side="left", fill="both", expand=True)

    def reload_list():
        lb.delete(0, "end")
        for n in projects.list_projects(PROJECTS_ROOT):
            lb.insert("end", ("▶ " if n == _state["project"] else "") + n)
        cur_lbl.configure(text="当前项目: " + _state["project"])

    def selected():
        sel = lb.curselection()
        if not sel:
            messagebox.showwarning("字体项目", "先在列表中选择一个项目",
                                   parent=top)
            return None
        return lb.get(sel[0]).replace("▶ ", "")

    def do_switch():
        name = selected()
        if name and name != _state["project"]:
            set_project(name)
            log("已切换到字体项目: %s" % name)
        top.destroy()

    def do_rename():
        name = selected()
        if not name:
            return
        new = simpledialog.askstring("重命名项目", "输入新名称:",
                                     initialvalue=name, parent=top)
        if not new or new == name:
            return
        new = new.strip()
        if not projects.valid_name(new):
            messagebox.showwarning("字体项目",
                                   "名称不能为空且不能含 \\/:*?\"<>|",
                                   parent=top)
        elif new in projects.list_projects(PROJECTS_ROOT):
            messagebox.showwarning("字体项目", "已存在同名项目", parent=top)
        else:
            try:
                projects.rename_project(PROJECTS_ROOT, name, new)
            except OSError as e:
                messagebox.showerror("字体项目", str(e), parent=top)
                return
            if _state["project"] == name:
                set_project(new)
            log("项目 %s 已重命名为 %s" % (name, new))
            reload_list()

    def do_delete():
        name = selected()
        if not name:
            return
        if not messagebox.askyesno(
                "删除项目", "确定删除项目「%s」?\n该项目的手写字形将被永久删除!"
                % name, parent=top):
            return
        if not messagebox.askyesno("再次确认", "真的删除?此操作不可恢复!",
                                   parent=top):
            return
        projects.delete_project(PROJECTS_ROOT, name)
        log("已删除字体项目: %s" % name)
        if _state["project"] == name:
            rest = projects.list_projects(PROJECTS_ROOT)
            set_project(rest[0] if rest else "project1")
        reload_list()

    def do_new():
        name = ent.get().strip()
        if not projects.valid_name(name):
            messagebox.showwarning(
                "字体项目", "请输入合法的项目名(不能含 \\/:*?\"<>|)",
                parent=top)
            return
        if name in projects.list_projects(PROJECTS_ROOT):
            messagebox.showwarning("字体项目", "已存在同名项目", parent=top)
            return
        projects.ensure_dirs(PROJECTS_ROOT, name)
        log("已新建字体项目: %s" % name)
        set_project(name)
        reload_list()

    btns = tk.Frame(top)
    btns.pack(fill="x", padx=10, pady=4)
    tk.Button(btns, text="切换", command=do_switch).pack(
        side="left", expand=True, fill="x", padx=2)
    tk.Button(btns, text="重命名", command=do_rename).pack(
        side="left", expand=True, fill="x", padx=2)
    tk.Button(btns, text="删除", command=do_delete).pack(
        side="left", expand=True, fill="x", padx=2)
    bottom = tk.Frame(top)
    bottom.pack(fill="x", padx=10, pady=(0, 10))
    ent = tk.Entry(bottom)
    ent.pack(side="left", expand=True, fill="x")
    tk.Button(bottom, text="新建", command=do_new).pack(side="left", padx=4)
    reload_list()


# ---------------- 打包 TTF ----------------
def build_font():
    try:
        chars = [chr(int(h, 16)) for h in sorted(_cut_hexset())]
        import cv2
        # 先读全部字形 → 按模式裁边界 → 矢量化
        imgs = {}
        for hexname in sorted(os.listdir(CUT_DIR)):
            if not hexname.lower().endswith(".png"):
                continue
            stem = hexname[:-4]
            # 只收 4 位十六进制码点命名的字形(排除诊断图等)
            if len(stem) != 4 or any(
                    c not in "0123456789ABCDEFabcdef" for c in stem):
                continue
            img = np_fromfile_img(os.path.join(CUT_DIR, hexname))
            imgs[int(stem, 16)] = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        if CROP_MIN.get():
            # 勾选: 每字裁到自身墨迹最小框(补白成方形防变形)
            cropped = {cp: vector.crop_ink(g) for cp, g in imgs.items()}
            log("裁剪: 每字单独裁到最小框")
        else:
            # 默认: 全字库共用一块公共边界(交边缘外侧无任何字的像素,
            # 统一裁掉不切掉像素)
            box = vector.common_bbox(imgs.values())
            if box:
                cropped = {cp: vector.crop_box(g, box)
                           for cp, g in imgs.items()}
                log("裁剪: 全字库公共边界 x[%d,%d] y[%d,%d]"
                    % (box[0], box[2], box[1], box[3]))
            else:
                cropped = imgs
                log("裁剪: 无公共交集, 保持原样")
        glyphs = {}
        for cp, gray in cropped.items():
            g = vector.glyph_from_image(gray, upem=1000,
                                        bold=BOLD.get())
            if g:
                glyphs[cp] = g
        if not glyphs:
            messagebox.showwarning("HandFont", "没有可用字形")
            return
        n = build_ttf.build_ttf(TTF_PATH, glyphs)
        r = verify.verify_ttf(TTF_PATH, chars)
        log("TTF 已生成: %s (%d 字形)" % (TTF_PATH, n))
        log("验证: cmap 覆盖 %d/%d, 缺失: %s"
            % (r["found"], r["total"], r["missing"] or "无"))
        # 渲染级校验: 逐字光栅化, 坏字形直接报错(而不是装上后回退默认字体)
        rc = verify.render_check(TTF_PATH, sorted(glyphs))
        if rc["broken"]:
            raise RuntimeError(
                "以下字形渲染为空, 打包中止: %s" % "".join(rc["broken"]))
        log("渲染校验: %d/%d 字形光栅化正常"
            % (len(glyphs) - len(rc["broken"]), len(glyphs)))
        html = preview.write_html_preview(TTF_PATH, sorted(glyphs))
        log("离线试字页: %s" % html)
        if messagebox.askyesno("HandFont", "安装字体(MyFont.ttf)?"):
            os.startfile(TTF_PATH)
    except Exception as e:
        log("打包失败: %s" % e)


def np_fromfile_img(path):
    import cv2
    import numpy as np
    return cv2.imdecode(np.fromfile(path, dtype=np.uint8), 1)


# ---------------- UI ----------------
ROOT.title("HandFont 手写字体生成器")
# 标题栏下方的小条: 左=字体项目按钮, 右=当前项目最后修改时间
projbar = tk.Frame(ROOT)
projbar.pack(side="top", fill="x")
btn_project = tk.Button(projbar, text="字体项目", command=open_projects)
btn_project.pack(side="left", padx=6, pady=2)
lbl_mtime = tk.Label(projbar, text="", anchor="e")
lbl_mtime.pack(side="right", padx=6)
ROOT.geometry("900x600")

tk.Label(ROOT, text="① 字符清单(支持 U+4E00-U+4E5F 范围/直接粘贴, 自动去重)")
chars_box = tk.Text(ROOT, height=4)
chars_box.pack(fill="x", padx=8)
chars_box.insert("1.0", "U+4E00-U+4E0B 你好世界")

# 写字区边长(1/2/3cm): 行列数/字框大小按边长自动安排
WRITE_CM = tk.StringVar(value="2")
_row0 = tk.Frame(ROOT)
_row0.pack(fill="x", padx=8, pady=(4, 0))
tk.Label(_row0, text="写字区边长:").pack(side="left")
ttk.Combobox(_row0, textvariable=WRITE_CM, values=["1", "2", "3"],
             width=3, state="readonly").pack(side="left", padx=4)
tk.Label(_row0, text="cm(行列数与字框大小自动安排)").pack(side="left")
# 字形裁剪模式: 勾选=每字裁到自身墨迹最小框; 不勾=全字库公共边界(不切像素)
CROP_MIN = tk.BooleanVar(value=False)
tk.Checkbutton(_row0, text="打包时每字单独裁到最小",
               variable=CROP_MIN).pack(side="right")
# 加粗模式: 勾选=打包时把细小笔画膨胀得粗一点
BOLD = tk.BooleanVar(value=False)
tk.Checkbutton(_row0, text="加粗模式",
               variable=BOLD).pack(side="right")


def gen_sheet():
    from handfont.chars import parse_chars
    _state["chars"] = parse_chars(chars_box.get("1.0", "end"))
    if not _state["chars"]:
        messagebox.showwarning("HandFont", "字符清单为空")
        return
    # 写字区边长(1/2/3cm) → 自动安排行列数与字框大小
    l = sheet.apply_layout(int(WRITE_CM.get()) * 10)
    # 勾选"只生成未写过的字": 已有裁切字形的字符不进练习纸
    if ONLY_NEW.get():
        todo = [c for c in _state["chars"]
                if not os.path.exists(os.path.join(CUT_DIR,
                                                   "%04X.png" % ord(c)))]
        log("过滤: 已写过 %d 字, 待写 %d 字" % (len(_state["chars"]) - len(todo),
                                               len(todo)))
        if not todo:
            messagebox.showinfo("HandFont", "清单里的字都已写过, 无需生成。")
            return
        _state["chars"] = todo
    pdf = os.path.join(OUT, "sheet.pdf")
    try:
        n = sheet.generate_pdf(_state["chars"], pdf)
    except OSError as e:
        log("生成失败: %s(文件可能被查看器占用, 关闭后重试)" % e)
        return
    log("已生成练习纸: %s (%d 页, %d 字符)" % (pdf, n, len(_state["chars"])))
    log("请打印后手写, 再采集图片。")


def load_txt_file(path):
    """读入 TXT → 每个字符(自动去重)生成练习纸 PDF。"""
    try:
        try:
            text = open(path, encoding="utf-8").read()
        except UnicodeDecodeError:
            text = open(path, encoding="gbk", errors="ignore").read()
        from handfont.chars import parse_chars
        chars = parse_chars(text)
        if not chars:
            messagebox.showwarning("HandFont", "TXT 中没有可用字符")
            return
        chars_box.delete("1.0", "end")
        chars_box.insert("1.0", "".join(chars))
        log("已导入 TXT: %s, 去重后 %d 字符" % (os.path.basename(path),
                                               len(chars)))
        gen_sheet()
    except Exception as e:
        log("导入失败: %s" % e)


def import_txt():
    """导入 TXT 文件 → 每个字符(自动去重)生成练习纸 PDF。

    不把原文整段塞进输入框(大文件会卡), 只填去重后的字符清单。
    """
    path = filedialog.askopenfilename(
        title="选择要导入的 TXT", filetypes=[("文本", "*.txt")])
    if not path:
        return
    load_txt_file(path)


def _cut_hexset():
    """cut/ 里实际存在的字形码点集合(大写 4 位 hex), 大小写不敏感。"""
    d = CUT_DIR
    if not os.path.isdir(d):
        return set()
    return {os.path.splitext(f)[0].upper() for f in os.listdir(d)
            if f.lower().endswith(".png")
            and len(os.path.splitext(f)[0]) == 4
            and all(c in "0123456789ABCDEFabcdef"
                    for c in os.path.splitext(f)[0])}


def check_missing():
    """检查缺失: 输入文字, 看哪些字符还没有手写字形。"""
    if _focus_or_none("missing"):
        return
    win = tk.Toplevel(ROOT)
    _wins["missing"] = win
    win.title("检查缺失 - 查看哪些字符还没有手写字形")
    win.attributes("-topmost", True)
    from handfont.chars import parse_chars
    box = tk.Text(win, height=6, width=48)
    box.pack(padx=10, pady=8)
    out = tk.Text(win, height=5, width=52, wrap="char",
                  font=("Microsoft YaHei", 10))
    out.pack(padx=10, pady=(0, 6))
    out.insert("1.0", "输入文字后点“检查”")
    out.config(state="disabled")           # 只读但仍可选中复制

    def show(text):
        out.config(state="normal")
        out.delete("1.0", "end")
        out.insert("1.0", text)
        out.config(state="disabled")

    def run():
        from handfont.chars import parse_chars
        chars = parse_chars(box.get("1.0", "end"))
        if not chars:
            show("请先输入文字")
            return
        missing = [c for c in chars
                   if "%04X" % ord(c) not in _cut_hexset()]
        txt = "共 %d 字: 已有字形 %d, 缺 %d" % (len(chars), len(chars) - len(missing),
                                               len(missing))
        if missing:
            txt += "\n缺字形字符: " + "".join(missing)
        else:
            txt += "\n全部都有字形了 ✓"
        show(txt)

    tk.Button(win, text="检查", command=run).pack(pady=6)


def custom_boxes():
    """自定义字框: 网格里每格填一个字(只能一个), 按位置生成 PDF。"""
    if _focus_or_none("custom"):
        return
    # 网格随当前边长档位
    sheet.apply_layout(int(WRITE_CM.get()) * 10)
    win = tk.Toplevel(ROOT)
    _wins["custom"] = win
    win.title("自定义字框(%d×%d, %dcm 字框) - 每格一个字, 留空不放"
              % (sheet.COLS, sheet.ROWS, int(sheet.WRITE / 10)))
    win.attributes("-topmost", True)
    tk.Label(win, text="在格子里输入字符(每格只能一个)，"
                       "对应练习纸上的位置；留空的格子不放字框。",
             font=("Microsoft YaHei", 9)).pack(anchor="w", padx=10, pady=4)
    frame = tk.Frame(win)
    frame.pack(padx=10, pady=6)
    entries = []
    for r in range(sheet.ROWS):
        for c in range(sheet.COLS):
            e = tk.Entry(frame, width=3, justify="center",
                         font=("Microsoft YaHei", 12))
            e.grid(row=r, column=c, padx=2, pady=2)
            e.bind("<KeyRelease>",
                   lambda ev, en=e: _one_char(en))
            entries.append(e)                      # 行优先 = 纸面顺序

    def gen():
        # 保留格位: 空格位留空串, 字框画在填字的原始位置而不是从头排
        chars = [(e.get() or "") for e in entries]
        placed = [c for c in chars if c]
        if not placed:
            messagebox.showwarning("HandFont", "没有放置任何字符")
            return
        _state["chars"] = placed
        chars_box.delete("1.0", "end")
        chars_box.insert("1.0", "".join(placed))
        pdf = os.path.join(OUT, "sheet.pdf")
        n = sheet.generate_pdf(chars, pdf)
        log("已生成自定义练习纸: %d 字框, %d 页" % (len(placed), n))
        win.destroy()

    tk.Button(win, text="生成 PDF", command=gen).pack(pady=6)


def _one_char(en):
    """输入框只保留最后输入的一个字符。"""
    v = en.get()
    if len(v) > 1:
        en.delete(0, "end")
        en.insert(0, v[-1])


btnrow2 = tk.Frame(ROOT)
btnrow2.pack(fill="x", padx=8, pady=4)
tk.Button(btnrow2, text="生成练习纸 PDF", command=gen_sheet).pack(
    side="left", expand=True, fill="x", padx=2)
tk.Button(btnrow2, text="📄 导入TXT生成练习纸", command=import_txt).pack(
    side="left", expand=True, fill="x", padx=2)
tk.Button(btnrow2, text="🔠 自定义字框", command=custom_boxes).pack(
    side="left", expand=True, fill="x", padx=2)
tk.Button(btnrow2, text="🔍 检查缺失", command=check_missing).pack(
    side="left", expand=True, fill="x", padx=2)
ONLY_NEW = tk.BooleanVar(value=False)   # 勾选=只把未写过的字放进练习纸
tk.Checkbutton(btnrow2, text="只生成未写过的字", variable=ONLY_NEW).pack(
    side="left", padx=6)

btnrow = tk.Frame(ROOT)
btnrow.pack(fill="x")
tk.Button(btnrow, text="📂 上传txt/pdf(自动识别)",
          command=pick_images).pack(side="left", expand=True, fill="x", padx=4)
tk.Button(btnrow, text="📸 摄像头采集(空格拍照)",
          command=cam_capture).pack(side="left", expand=True, fill="x", padx=4)
btn_scr = tk.Button(btnrow, text="🖥 屏幕框选采集",
                    command=screen_capture)
btn_scr.pack(side="left", expand=True, fill="x", padx=4)
tk.Button(btnrow, text="📂 导入TTF叠加",
          command=import_ttf).pack(side="left", expand=True, fill="x", padx=4)

drop = tk.Label(ROOT, text="② 采集后自动识别 → 下方预览已裁切的字"
                + (" (也可拖拽图片到窗口)" if HAS_DND else ""), anchor="w")
drop.pack(fill="x", padx=8)

cnt = tk.Label(ROOT, text="已裁切 0 字", anchor="w")
cnt.pack(fill="x", padx=8)

# 字形预览: 横向滚动, 每格 缩略图+字符+删除按钮
prev_canvas = tk.Canvas(ROOT, height=140, bg="#f5f5f5")
prev_canvas.pack(fill="x", padx=8)
prev_bar = tk.Scrollbar(ROOT, orient="horizontal", command=prev_canvas.xview)
prev_bar.pack(fill="x", padx=8)
prev_canvas.configure(xscrollcommand=prev_bar.set)
prev_inner = tk.Frame(prev_canvas)
prev_canvas.create_window((0, 0), window=prev_inner, anchor="nw")

btn4 = tk.Button(ROOT, text="矢量化 → 打包 TTF → 验证", command=build_font)
btn4.pack(fill="x", padx=8, pady=4)

txt = scrolledtext.ScrolledText(ROOT, height=8, state="disabled")
txt.pack(fill="both", expand=True, padx=8, pady=4)

if HAS_DND:
    ROOT.drop_target_register(DND_FILES)
    ROOT.dnd_bind("<<Drop>>", on_drop)

moved = projects.migrate_legacy(PROJECTS_ROOT)
if moved:
    log("已将旧数据整理进项目 project1: %s" % ", ".join(moved))
set_project(projects.load_current(MARKER_PATH, PROJECTS_ROOT))
log("当前项目目录: " + OUT)

if __name__ == "__main__":
    ROOT.mainloop()
