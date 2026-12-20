# -*- coding: utf-8 -*-
"""图像采集: 摄像头拍照 + 屏幕框选采集。

- capture_camera : 打开摄像头实时预览, 把练习纸展平对准后按空格拍照;
- select_region  : 全屏半透明遮罩上拖框选择屏幕区域;
- capture_screen : 框选后立即抓取一帧屏幕画面并保存。

返回保存的图片路径, 取消返回 None。
所有按键在 OpenCV 预览窗口中按: 空格=保存, Esc=取消。
"""
import os
import time

import cv2
import numpy as np

PREVIEW_MAX = 900            # 预览窗口最长边(像素), 仅显示用


def _save(img, save_dir, prefix):
    os.makedirs(save_dir, exist_ok=True)
    path = os.path.join(save_dir, "%s_%s.png" % (prefix, time.strftime("%H%M%S")))
    cv2.imencode(".png", img)[1].tofile(path)
    return path


def _resize_preview(img):
    h, w = img.shape[:2]
    scale = min(1.0, PREVIEW_MAX / max(h, w))
    return cv2.resize(img, (int(w * scale), int(h * scale))) if scale < 1 else img


def capture_camera(save_dir, cam_index=0):
    """打开摄像头, 空格拍照返回路径, Esc 取消返回 None。"""
    cap = cv2.VideoCapture(cam_index, cv2.CAP_DSHOW)  # Windows 下 DSHOW 打开更快
    if not cap.isOpened():
        raise RuntimeError("无法打开摄像头(索引 %d)" % cam_index)
    path = None
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                raise RuntimeError("摄像头读取失败")
            cv2.imshow("camera - SPACE=capture ESC=cancel",
                       _resize_preview(frame))
            key = cv2.waitKey(30) & 0xFF
            if key == 32:                              # 空格
                path = _save(frame, save_dir, "cam")
                break
            if key == 27:                              # Esc
                break
    finally:
        cap.release()
        cv2.destroyAllWindows()
    return path


def select_region(parent=None):
    """全屏截图上拖拽框选 → 返回截图内坐标 (l, t, r, b), Esc 取消 None。

    先抓一帧全屏截图, 再全屏显示该截图供拖框(截图优先, 不用透明遮罩,
    避免透明层看不清/拖不动的问题):
    - parent 给主窗口时用 Toplevel + wait_window(GUI 内安全, 无嵌套 mainloop);
    - 框太小(<10px)视为误操作, 同样取消。
    """
    import tkinter as tk
    from PIL import Image, ImageGrab, ImageTk
    shot = np.array(ImageGrab.grab(all_screens=True))       # RGB 全虚拟屏
    sh, sw = shot.shape[:2]

    own = parent is None
    root = tk.Tk() if own else tk.Toplevel(parent)
    root.attributes("-fullscreen", True)
    root.attributes("-topmost", True)
    root.configure(bg="black", cursor="crosshair")
    canvas = tk.Canvas(root, bg="black", highlightthickness=0,
                       cursor="crosshair")
    canvas.pack(fill="both", expand=True)
    # 截图缩放到与屏幕等宽(高 DPI 下截图可能比窗口逻辑尺寸大)
    scale = min(1.0, root.winfo_screenwidth() / sw)
    disp = cv2.resize(shot, (int(sw * scale), int(sh * scale)))
    photo = ImageTk.PhotoImage(Image.fromarray(disp))
    root.imgref = photo                                     # 防 GC
    canvas.create_image(0, 0, anchor="nw", image=photo)
    tip = canvas.create_text(
        0, 40, anchor="nw", text="按住左键拖拽框选采集区域, Esc 取消",
        fill="#ff5555", font=("Microsoft YaHei", 16))
    st = {"drag": False, "x0": 0, "y0": 0, "rect": None, "result": None}
    closed = {"done": False}

    def finish():
        """标准关闭流程: 幂等销毁, 防重复销毁与销毁后碰控件的 !frame 错。"""
        if closed["done"]:
            return
        closed["done"] = True
        try:
            root.destroy()
        except Exception:
            pass

    def press(e):
        st["drag"] = True
        st["x0"], st["y0"] = e.x, e.y

    def drag(e):
        if not st["drag"] or not root.winfo_exists():
            return
        if st["rect"]:
            canvas.delete(st["rect"])
        st["rect"] = canvas.create_rectangle(
            st["x0"], st["y0"], e.x, e.y, outline="red", width=2)

    def release(e):
        if not st["drag"] or not root.winfo_exists():
            finish()
            return
        l, t = min(st["x0"], e.x), min(st["y0"], e.y)
        r, b = max(st["x0"], e.x), max(st["y0"], e.y)
        if r - l > 10 and b - t > 10:            # 换算回截图像素坐标
            st["result"] = (int(l / scale), int(t / scale),
                            int(r / scale), int(b / scale))
        finish()

    def cancel(e=None):
        st["result"] = None
        finish()

    canvas.bind("<ButtonPress-1>", press)
    canvas.bind("<B1-Motion>", drag)
    canvas.bind("<ButtonRelease-1>", release)
    root.bind("<Escape>", cancel)
    root.protocol("WM_DELETE_WINDOW", cancel)    # 点 X 走同一标准关闭流程
    if own:
        root.mainloop()
    else:
        root.wait_window()
    return st["result"]


def capture_screen(save_dir, parent=None):
    """屏幕框选采集: 框选后裁出该区域并保存, 取消返回 None。"""
    from PIL import ImageGrab
    shot = np.array(ImageGrab.grab(all_screens=True))       # RGB 全虚拟屏
    rect = select_region(parent=parent)
    if not rect:
        return None
    l, t, r, b = rect
    frame = cv2.cvtColor(shot[t:b, l:r], cv2.COLOR_RGB2BGR)
    return _save(frame, save_dir, "scr")


def live_screen(save_dir, parent=None, interval=1000, on_capture=None,
                register=None):
    """屏幕连续识别: 常驻窗口实时预览框选区域(1 次/s 刷新)。

    - 打开即全屏截图上框选一次采集区域;
    - 窗口内实时刷新该区域画面, 可随时重新框选("框选"按钮);
    - 空格 = 尝试识别一次(保存后回调 on_capture(path));
    - Esc/点 X = 关闭窗口。返回最后一次识别的路径(无则 None)。
    """
    import tkinter as tk
    from PIL import Image, ImageGrab, ImageTk

    rect = select_region(parent=parent)
    if not rect:
        return None
    st = {"rect": rect, "last": None}

    own = parent is None
    root = tk.Tk() if own else tk.Toplevel(parent)
    if register:
        register(root)
    root.title("屏幕连续识别 - 空格=识别 Esc=退出")
    root.attributes("-topmost", True)
    canvas = tk.Canvas(root, bg="black", highlightthickness=0)
    canvas.pack(fill="both", expand=True)
    bar = tk.Frame(root)
    bar.pack(fill="x")
    tip = tk.Label(bar, text="空格=识别一次  框选=重选区域  Esc=退出",
                   font=("Microsoft YaHei", 9))
    tip.pack(side="left", padx=6)

    def reselect():
        r = select_region(parent=root)
        if r:
            st["rect"] = r

    tk.Button(bar, text="框选", command=reselect).pack(side="right", padx=6)

    def refresh():
        if not root.winfo_exists():
            return
        l, t, r, b = st["rect"]
        shot = np.array(ImageGrab.grab(bbox=(l, t, r, b), all_screens=True))
        photo = ImageTk.PhotoImage(Image.fromarray(shot))
        root.imgref = photo                                  # 防 GC
        canvas.delete("all")
        canvas.create_image(0, 0, anchor="nw", image=photo)
        root.after(interval, refresh)

    def on_key(e):
        if e.keysym == "Escape":
            finish()
        elif e.keysym == "space":
            l, t, r, b = st["rect"]
            shot = np.array(ImageGrab.grab(bbox=(l, t, r, b),
                                           all_screens=True))
            frame = cv2.cvtColor(shot, cv2.COLOR_RGB2BGR)
            # 固定文件名覆写: 连续识别不留一屏一个的文件
            p = os.path.join(save_dir, "scr.png")
            cv2.imencode(".png", frame)[1].tofile(p)
            st["last"] = p
            if on_capture:
                on_capture(st["last"])

    closed = {"done": False}

    def finish():
        if closed["done"]:
            return
        closed["done"] = True
        try:
            root.destroy()
        except Exception:
            pass

    root.bind("<KeyPress>", on_key)
    root.protocol("WM_DELETE_WINDOW", finish)
    root.focus_force()
    refresh()
    if own:
        root.mainloop()
    else:
        root.wait_window()
    return st["last"]
