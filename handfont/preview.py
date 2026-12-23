# -*- coding: utf-8 -*-
"""打包后的离线试字页: TTF 内嵌 base64(浏览器 CORS 禁止 file:// 直接
引用本地字体文件, 内嵌是离线场景唯一可靠方式), 打字→实时预览。"""
import base64
import html
import json
import os

from . import sheet

HTML_TMPL = """<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<title>MyHandFont 离线试字</title>
<style>
@font-face {
  font-family: MyHandFont;
  src: url("data:font/ttf;base64,__FONT_B64__") format("truetype");
}
body { font-family: MyHandFont, "Microsoft YaHei", serif;
       background:#fafafa; margin:24px; color:#222; }
h1 { font-size: 20px; }
#type { width: 96%; height: 80px; font-size: 28px; padding: 8px; }
#out { min-height: 120px; font-size: 40px; line-height: 1.6;
       border: 1px solid #ccc; background: #fff; padding: 12px;
       white-space: pre-wrap; word-break: break-all; }
.grid span { display: inline-block; width: 52px; height: 52px;
             text-align: center; line-height: 52px; font-size: 30px;
             border: 1px solid #eee; margin: 2px; background: #fff; }
input[type=range] { vertical-align: middle; }
</style>
</head>
<body>
<h1>MyHandFont 离线试字</h1>
<p>输入任意文字实时预览(已写入的字形显示手写体, 未写入的留空不替换):</p>
<textarea id="type" oninput="upd()">__SAMPLE__</textarea>
<p>字号 <input id="fs" type="range" min="16" max="120" value="40"
      oninput="document.getElementById('out').style.fontSize=this.value+'px'"></p>
<div id="out">__SAMPLE__</div>
<h2>已覆盖字形</h2>
<div class="grid">__CHARS__</div>
<script>
var covered = "__COVERED__";
function upd() {
  var t = document.getElementById('type').value;
  var out = '';
  for (var i = 0; i < t.length; i++) {
    // 已写入的字形显示手写体; 未写入的留空(纯白), 不回退系统字体
    out += covered.indexOf(t[i]) >= 0 ? t[i] : '\\u3000';
  }
  document.getElementById('out').textContent = out;
}
document.fonts.load('40px MyHandFont').then(function() {
  var ok = document.fonts.check('40px MyHandFont');
  document.getElementById('fst').textContent = ok
    ? '✓ 手写字体已加载(覆盖字形见下方网格)'
    : '✗ 未检测到手写字体, 当前为系统字体';
});
</script>
</body>
</html>
"""


def write_html_preview(ttf_path, codepoints):
    """TTF 内嵌 base64 生成离线试字页 → 返回 HTML 路径。"""
    with open(ttf_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    grid = "".join("<span>%s</span>" % html.escape(chr(cp))
                   for cp in sorted(codepoints))
    # 默认文字用已覆盖字形样本, 打开页面即看到手写体
    sample = "".join(chr(cp) for cp in sorted(codepoints))[:16]
    covered = "".join(chr(cp) for cp in sorted(codepoints))
    page = (HTML_TMPL.replace("__FONT_B64__", b64)
                     .replace("__CHARS__", grid)
                     .replace("__COVERED__", covered)
                     .replace("__SAMPLE__", html.escape(sample)))
    # 离线试字页放在 output 外(脚本/exe 目录), 不随项目切换而移动
    path = os.path.join(sheet.app_dir(), "离线试字.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(page)
    return path
