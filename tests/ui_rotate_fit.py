# -*- coding: utf-8 -*-
"""旋转页面 / 自适应模式（适应宽度、整页）的回归测试：
UI 线程不能被 fit 与滚动条互相触发卡死。

复现条件：打开文档后默认是「适应宽度」。某些窗口高度下，fit 出来的页面
高度刚好卡在滚动条显隐的临界点上：

    滚动条出现 → 视口变窄 → fit 变小 → 页面放得下 → 滚动条消失
    → 视口变宽 → fit 变大 → 页面又放不下 → 滚动条出现 → ...

于是 viewport 的 Resize 事件永远处理不完，窗口看起来就是卡死了。
用户点「旋转」时页面长宽互换，恰好最容易落进这个临界区间。

这个脚本在离屏窗口里，用一批窗口高度（逐个靠近临界点）反复旋转页面，
同时统计 fit 的调用次数；失控就立刻判失败。父进程再套一层超时，
修复前能稳定复现为失败（卡死），修复后很快跑完。

运行： python tests/ui_rotate_fit.py    （需要 PySide6 或 PyQt5）
"""

import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def pump(app, seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.004)
    app.processEvents()


def worker():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, ROOT)

    from pdfstudio.qtcompat import QtCore, QtWidgets
    from pdfstudio.ui import theme
    from pdfstudio.ui.main_window import MainWindow

    app = QtWidgets.QApplication(sys.argv)
    theme.apply(app)
    win = MainWindow()
    win.setAttribute(QtCore.Qt.WA_DontShowOnScreen, True)
    win.resize(1280, 860)
    win.show()
    pump(app, 0.25)
    win.open_path(os.path.join(ROOT, "samples", "sample.pdf"))
    pump(app, 1.0)

    # 计数器的上限不是拍脑袋：正常一次旋转最多触发 2 次 set_zoom
    # （换方向导致滚动条切换时才会再算一遍，第二遍算出同一个 zoom 会直接返回）。
    # 给到 8 已经非常宽松，而失控的循环一秒能调用上千次。
    counts = {"n": 0}
    limit = 8
    orig_set_zoom = win.page_view.set_zoom

    def counted_set_zoom(*args, **kwargs):
        counts["n"] += 1
        if counts["n"] > 200:  # 兜底：绝不让测试自己卡在死循环里
            sys.stdout.write("FAIL: 旋转后 fit 重算失控（UI 线程死循环）\n")
            sys.stdout.flush()
            os._exit(2)
        return orig_set_zoom(*args, **kwargs)

    win.page_view.set_zoom = counted_set_zoom

    tested = 0
    # 两种适应模式都会在 Resize 时重算 fit，都要覆盖。
    for mode in ("width", "page"):
        if mode == "width":
            win.fit_width()
        else:
            win.fit_page()
        pump(app, 0.15)
        # 旋转 90° 会切换横竖，临界窗口高度就落在滚动条显隐翻转的那一小段
        # （只有十来像素高）。步长 2 保证不会从这段中间跳过去。
        for height in range(800, 981, 2):
            win.resize(1280, height)
            pump(app, 0.06)
            counts["n"] = 0
            win.rotate_pages([0], 90)
            pump(app, 0.14)
            tested += 1
            if counts["n"] > limit:
                sys.stdout.write(
                    "FAIL: 窗口 1280x%d（%s）旋转后 fit 被触发 %d 次（正常 <= %d）\n"
                    % (height, mode, counts["n"], limit))
                sys.stdout.flush()
                os._exit(2)
            # 旋转后仍应保持适应状态：缩放贴合「扣掉滚动条占位」后的视口，
            # 不是停在旋转前的旧比例上。
            zoom = win.page_view.zoom
            page_w, page_h = win.doc.page_size(0)
            avail_w, avail_h = win.page_view._fit_viewport_size()
            edge = win.page_view.MARGIN * 2 + 8
            if mode == "width":
                wanted = (avail_w - edge) / page_w
            else:
                wanted = min((avail_w - edge) / page_w, (avail_h - edge) / page_h)
            if abs(zoom - wanted) > 0.002:
                sys.stdout.write(
                    "FAIL: 窗口 1280x%d（%s）旋转后没有重新适应：zoom=%.4f 期望 %.4f\n"
                    % (height, mode, zoom, wanted))
                sys.stdout.flush()
                os._exit(3)

    # 手动缩放（Ctrl+滚轮走的就是 set_zoom → zoomEdited 这条路）不能被
    # 旋转后的自动适应再覆盖回 fit 比例。
    win.fit_width()
    pump(app, 0.15)
    win.page_view.set_zoom(2.0)
    win.page_view.zoomEdited.emit(win.page_view.zoom)
    pump(app, 0.08)
    counts["n"] = 0
    win.rotate_pages([0], 90)
    pump(app, 0.2)
    if abs(win.page_view.zoom - 2.0) > 0.002 or counts["n"]:
        sys.stdout.write(
            "FAIL: 手动缩放 200%% 后旋转被自动适应覆盖：zoom=%.4f，fit 调用 %d 次\n"
            % (win.page_view.zoom, counts["n"]))
        sys.stdout.flush()
        os._exit(4)

    sys.stdout.write("OK: %d 个窗口尺寸 × 适应模式下旋转页面，fit 均收敛并重新贴合页面\n" % tested)
    sys.stdout.flush()
    return 0


def main():
    if "--worker" in sys.argv:
        return worker()
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        proc = subprocess.run(
            [sys.executable, os.path.abspath(__file__), "--worker"],
            env=env, timeout=240)
    except subprocess.TimeoutExpired:
        print("FAIL: 旋转页面后窗口卡死（子进程超时 240s 未退出）")
        return 1
    if proc.returncode != 0:
        print("FAIL: 子进程返回 %d" % proc.returncode)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
