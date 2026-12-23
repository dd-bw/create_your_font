# -*- coding: utf-8 -*-
"""字体项目管理: output/ 下每个子目录 = 一个独立项目, 数据彼此隔离。

项目目录结构: output/<项目名>/cut/XXXX.png、MyFont.ttf、sheet.pdf 等。
项目清单不落库 —— 每次现场扫描 output/ 的一级子目录得到, 因此把别处
的项目文件夹直接粘贴进 output/ 也能被识别并导入。
"""
import os
import shutil

# 项目目录里必须至少存在其一才算合法项目(防止把无关目录误认为项目)
_MARKERS = ("cut", "MyFont.ttf", "sheet.pdf")

_INVALID = '\\/:*?"<>|'


def list_projects(root):
    """现场扫描 root 下的一级子目录, 返回项目名列表(按名称排序)。"""
    out = []
    if not os.path.isdir(root):
        return out
    for d in sorted(os.listdir(root)):
        p = os.path.join(root, d)
        if not os.path.isdir(p) or d.startswith((".", "_")):
            continue
        if any(os.path.exists(os.path.join(p, m)) or
               os.path.isdir(os.path.join(p, m)) for m in _MARKERS):
            out.append(d)
    return out


def ensure_dirs(root, name):
    """确保项目目录及其 cut/ 子目录存在。"""
    os.makedirs(os.path.join(root, name, "cut"), exist_ok=True)


def valid_name(name):
    """项目名合法性: 非空、不含路径非法字符。"""
    return bool(name) and not any(c in name for c in _INVALID)


def save_current(marker_path, name):
    """把当前项目名存入 marker 文件(与 main.py 同目录, 不随项目数据走)。"""
    try:
        with open(marker_path, "w", encoding="utf-8") as f:
            f.write(name)
    except OSError:
        pass


def load_current(marker_path, root):
    """读取上次打开的项目名; 无效则回退到第一个项目或默认 project1。"""
    try:
        with open(marker_path, encoding="utf-8") as f:
            cur = f.read().strip()
    except OSError:
        cur = ""
    if cur and cur in list_projects(root):
        return cur
    names = list_projects(root)
    return names[0] if names else "project1"


def rename_project(root, old, new):
    """重命名项目目录(old → new), 名称冲突时抛 OSError。"""
    if os.path.exists(os.path.join(root, new)):
        raise OSError("已存在同名项目: %s" % new)
    os.rename(os.path.join(root, old), os.path.join(root, new))


def delete_project(root, name):
    """删除整个项目目录(含手写字形, 调用方须已做双重确认)。"""
    shutil.rmtree(os.path.join(root, name))


def migrate_legacy(root):
    """把旧版布局(数据直接散在 output/ 下)迁移进项目 project1。

    已存在任何项目时不做任何事(幂等)。
    返回迁移的文件/目录名列表(无迁移则空列表)。
    """
    if list_projects(root):
        return []
    legacy = []
    for name in os.listdir(root):
        p = os.path.join(root, name)
        if name == "selftest_cut":      # 自测目录留在 output 根, 不属于项目
            continue
        if os.path.isdir(p) or name.startswith("诊断") or \
                name.endswith((".ttf", ".pdf", ".png")):
            legacy.append(name)
    if not legacy:
        return []
    ensure_dirs(root, "project1")
    moved = []
    for name in legacy:
        try:
            shutil.move(os.path.join(root, name),
                        os.path.join(root, "project1", name))
            moved.append(name)
        except OSError:
            continue
    return moved
