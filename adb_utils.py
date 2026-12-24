# -*- coding: utf-8 -*-
"""
刷课自动化 - ADB 与设备操作工具模块
封装 adb 命令调用、截图、OCR、点击、滚动、方向检测等基础能力
"""
import os
import re
import subprocess
import time
import itertools
import xml.etree.ElementTree as ET

import numpy as np
import cv2

import config

# 全局缓存 RapidOCR 引擎（懒加载，避免重复初始化）
# 注：已从 easyocr(torch) 替换为 rapidocr_onnxruntime，体积更小、打包友好、无 torch 依赖
_reader = None

# 当前选定的设备序列号；所有 adb 命令都带 -s 绑定它。
# 不绑定时，只要电脑上同时连着两台设备（例如模拟器开了两个实例、或 MuMu+雷电同时开着），
# adb 会直接报 "more than one device/emulator"，所有命令输出为空 → 脚本就会一直
# 提示“读不到界面控件”。
_DEVICE = None
_LAST_ERR = ""

# 这些是全局命令，不能带 -s
_ADB_GLOBAL_CMDS = {"devices", "connect", "disconnect", "version", "start-server",
                    "kill-server", "mdns", "pair", "help", "devices-l"}


def select_device(serial):
    """绑定要操作的设备（之后所有 adb 命令自动加 -s）"""
    global _DEVICE
    _DEVICE = serial or None
    return _DEVICE


def current_device():
    return _DEVICE


def last_adb_error():
    """最近一次 adb 调用的错误信息（用于日志诊断）"""
    return _LAST_ERR


def adb_ready():
    """adb 是否真的能执行（换电脑后没装 adb / 路径不对时返回 False）"""
    try:
        r = subprocess.run([config.ADB_PATH, "version"],
                           capture_output=True, timeout=10)
        return r.returncode == 0
    except Exception:
        return False


def run_adb(*args, timeout=15):
    """执行 adb 命令，返回 stdout 字符串（已绑定设备时自动带 -s）"""
    global _LAST_ERR
    cmd = [config.ADB_PATH]
    if _DEVICE and args and args[0] not in _ADB_GLOBAL_CMDS:
        cmd += ["-s", _DEVICE]
    cmd += list(args)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=timeout, encoding="utf-8", errors="replace")
        out = r.stdout or ""
        err = (r.stderr or "").strip()
        if r.returncode != 0 and not out.strip():
            _LAST_ERR = err or out.strip()
        elif err and any(k in err.lower() for k in ("error", "more than one", "failed to")):
            _LAST_ERR = err
        return out
    except subprocess.TimeoutExpired:
        _LAST_ERR = "adb 命令超时：" + " ".join(str(a) for a in args[:3])
        return ""
    except (FileNotFoundError, OSError) as e:
        # 找不到 adb.exe 时不要把 traceback 甩给用户，返回空让上层给中文提示
        _LAST_ERR = str(e)
        return ""


def get_devices():
    """获取已连接且状态正常的设备列表（只认 state=device）"""
    out = run_adb("devices")
    devices = []
    for line in out.strip().splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            devices.append(parts[0])
    return devices


def _foreground_pkg(serial):
    """取某台设备当前前台应用的包名，失败返回空串"""
    try:
        r = subprocess.run([config.ADB_PATH, "-s", serial, "shell", "dumpsys", "window", "displays"],
                           capture_output=True, text=True, timeout=8,
                           encoding="utf-8", errors="replace")
        txt = r.stdout or ""
    except Exception:
        return ""
    m = re.findall(r"mControlTarget=Window\{\S+\s+\S+\s+([a-zA-Z0-9_.]+)/", txt)
    if m:
        return m[-1]
    m = re.findall(r"mCurrentFocus=Window\{\S+\s+\S+\s+([a-zA-Z0-9_.]+)/", txt)
    if m:
        return m[-1]
    for pkg in ("com.chaoxing.mobile",):
        if pkg in txt:
            return pkg
    return ""


def _pick_best_device(devices):
    """多设备时优先选前台正在运行学习通的那台，其次保持已选定的那台"""
    if not devices:
        return None
    if _DEVICE and _DEVICE in devices:
        return _DEVICE
    for d in devices:
        try:
            if "chaoxing" in _foreground_pkg(d):
                return d
        except Exception:
            continue
    return devices[0]


def auto_connect_emulator():
    """
    自动探测并连接安卓模拟器（也兼容已连手机），并绑定选中的设备。
    返回设备序列号，或 None（都没找到）
    """
    # 1. 先检查是否已有设备在线（多台时挑学习通那台，并绑定 -s）
    devices = get_devices()
    if devices:
        ser = _pick_best_device(devices)
        select_device(ser)
        return ser

    # 2. 尝试连接常见模拟器 ADB 端口
    for addr, name in config.EMULATOR_PORTS:
        run_adb("connect", addr)
        time.sleep(1.0)
        devices = get_devices()
        if devices:
            ser = _pick_best_device(devices)
            print(f"  ✅ 已连接模拟器 {name} ({ser})")
            return ser

    return None


def get_resolution():
    """获取设备分辨率，返回 (width, height) 物理像素"""
    out = run_adb("shell", "wm", "size")
    # 形如 "Physical size: 1080x2400"
    for line in out.strip().splitlines():
        if "size" in line.lower() or "x" in line:
            nums = line.split(":")[-1].strip()
            if "x" in nums:
                w, h = nums.split("x")
                return int(w.strip()), int(h.strip())
    return 1080, 2400


def get_orientation():
    """获取当前屏幕方向，基于截图实际尺寸（wm size 返回固定物理值，不可靠）"""
    img = screenshot_to_cv()
    if img is None:
        return "portrait"
    h, w = img.shape[:2]
    return "landscape" if w > h else "portrait"


def get_screen_size():
    """获取当前屏幕实际宽高（基于截图，能反映横竖屏）"""
    img = screenshot_to_cv()
    if img is None:
        return get_resolution()
    h, w = img.shape[:2]
    return w, h


def screenshot(path=None):
    """
    截屏保存到本地，返回图片路径。
    优先 `adb exec-out screencap -p` 直传（一次 adb 调用，约 0.3s）；
    旧做法先存 /sdcard 再 pull 要 1s 左右，点画面唤出控件后经常还没来得及
    截图控件就又自动隐藏了。直传失败再退回旧做法。
    """
    if path is None:
        os.makedirs(config.SCREENSHOT_DIR, exist_ok=True)
        path = os.path.join(config.SCREENSHOT_DIR, "screen.png")
    if os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass
    cmd = [config.ADB_PATH]
    if _DEVICE:
        cmd += ["-s", _DEVICE]
    cmd += ["exec-out", "screencap", "-p"]
    for _ in range(3):
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=20)
            data = r.stdout or b""
            if len(data) > 1024 and data[:8] == b"\x89PNG\r\n\x1a\n":
                with open(path, "wb") as f:
                    f.write(data)
                if cv2.imread(path) is not None:
                    return path
        except (subprocess.TimeoutExpired, OSError):
            pass
        time.sleep(0.25)
    # 兜底：先存 /sdcard 再 pull
    for _ in range(2):
        run_adb("shell", "screencap", "-p", "/sdcard/screen.png")
        time.sleep(0.2)
        run_adb("pull", "/sdcard/screen.png", path)
        time.sleep(0.1)
        if cv2.imread(path) is not None:
            return path
    return path


_LAST_SIZE = None


def screenshot_to_cv():
    """截屏并返回 OpenCV 图像 (BGR)，失败返回 None"""
    global _LAST_SIZE
    path = screenshot()
    img = cv2.imread(path)
    if img is None:
        # 再试一次
        time.sleep(0.5)
        path = screenshot()
        img = cv2.imread(path)
    if img is not None:
        _LAST_SIZE = (img.shape[1], img.shape[0])
    return img


def last_screen_size():
    """最近一次截图的实际宽高 (w,h)；还没截过图时返回 None"""
    return _LAST_SIZE


def tap(x, y):
    """点击屏幕坐标"""
    run_adb("shell", "input", "tap", str(int(x)), str(int(y)))


def swipe(x1, y1, x2, y2, duration=500):
    """滑动屏幕"""
    run_adb("shell", "input", "swipe",
            str(int(x1)), str(int(y1)), str(int(x2)), str(int(y2)), str(int(duration)))


def key_back():
    """按返回键"""
    run_adb("shell", "input", "keyevent", "4")


def get_reader():
    """懒加载 RapidOCR 引擎（中英文识别，基于 onnxruntime，无需 torch）"""
    global _reader
    if _reader is None:
        from rapidocr_onnxruntime import RapidOCR
        _reader = RapidOCR()
    return _reader


def ocr_image(cv_img):
    """
    对 OpenCV 图像做 OCR，返回 [(文本, 置信度, 中心x, 中心y), ...]
    RapidOCR 返回格式: [[box(4点), text, score(str)], ...]
    """
    if cv_img is None:
        return []
    reader = get_reader()
    result, _ = reader(cv_img)
    parsed = []
    if not result:
        return parsed
    for item in result:
        box, text, score = item
        try:
            conf = float(score)
        except (ValueError, TypeError):
            conf = 0.5
        if conf < 0.3:
            continue
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        cx = sum(xs) / len(xs)
        cy = sum(ys) / len(ys)
        parsed.append((text, conf, cx, cy))
    return parsed


def ocr_screen():
    """截屏并 OCR，返回 [(文本, 置信度, 中心x, 中心y), ...]"""
    img = screenshot_to_cv()
    return ocr_image(img), img


def find_text(ocr_results, keywords, contains=True):
    """
    在 OCR 结果中查找包含关键词的文本
    返回 [(text, conf, cx, cy), ...] 匹配项
    """
    matched = []
    for (text, conf, cx, cy) in ocr_results:
        if contains:
            if any(k in text for k in keywords):
                matched.append((text, conf, cx, cy))
        else:
            if any(k == text for k in keywords):
                matched.append((text, conf, cx, cy))
    return matched


def tap_text(ocr_results, keywords, offset_x=0, offset_y=0):
    """找到含关键词的文本并点击其中心，返回是否成功"""
    m = find_text(ocr_results, keywords)
    if m:
        text, conf, cx, cy = m[0]
        tap(cx + offset_x, cy + offset_y)
        return True
    return False


def image_diff_ratio(img1, img2):
    """计算两帧图像的差异比例"""
    if img1 is None or img2 is None:
        return 1.0
    if img1.shape != img2.shape:
        return 1.0
    diff = cv2.absdiff(img1, img2)
    gray = cv2.cvtColor(diff, cv2.COLOR_BGR2GRAY)
    _, thresh = cv2.threshold(gray, 30, 255, cv2.THRESH_BINARY)
    return np.sum(thresh > 0) / (thresh.shape[0] * thresh.shape[1])


def generate_option_combinations(n_options):
    """生成多选穷举顺序: 1个组合 -> 2个 -> ... -> n个"""
    options = list(range(n_options))
    for k in range(1, n_options + 1):
        for combo in itertools.combinations(options, k):
            yield combo


def get_option_positions(ocr_results):
    """
    从 OCR 结果中提取选项 A/B/C/D 的位置
    返回按字母排序的 [(letter, cx, cy), ...]
    兼容多种格式： "A. 对" "A、民本思想" "A。对" "B错" "A" 等
    """
    options = []
    for (text, conf, cx, cy) in ocr_results:
        t = text.strip()
        # 首字符是 A/B/C/D 即视为选项（覆盖 "A." "A、" "A。" "A对" "A错" 等）
        if t and t[0] in "ABCD":
            # 排除误识别（如单独的字母出现在题号里，但题号一般是数字）
            # 仅当文本较短或是标准选项格式时才算
            options.append((t[0], cx, cy))
    # 去重（按字母，保留第一个出现的位置）
    seen = {}
    for letter, cx, cy in options:
        if letter not in seen:
            seen[letter] = (cx, cy)
    return sorted(seen.items())


def detect_quiz_popup(ocr_results):
    """
    检测屏幕上是否有答题弹窗
    返回题型: 'judge' | 'single' | 'multi' | None
    """
    text_all = "".join(t[0] for t in ocr_results)
    if "判断题" in text_all:
        return "judge"
    if "多选题" in text_all or "多选" in text_all:
        return "multi"
    if "单选题" in text_all or "单选" in text_all:
        return "single"
    # 兜底：有选项字母 + 有提交按钮，视为答题弹窗
    has_option = get_option_positions(ocr_results)
    has_submit = any(k in text_all for k in ["提交", "确定", "确认", "交卷"])
    if has_option and has_submit:
        # 2个选项默认判断题
        return "judge" if len(has_option) <= 2 else "single"
    return None


def get_submit_button(ocr_results):
    """找到提交按钮坐标，返回 (cx, cy) 或 None"""
    for (text, conf, cx, cy) in ocr_results:
        t = text.strip()
        if t in ("提交", "确定", "确认", "交卷") or t == "提交":
            return (cx, cy)
    return None


def handle_quiz(ocr_results):
    """
    统一处理答题弹窗：选选项 + 提交，靠弹窗是否重弹判断对错
    返回 True 表示弹窗已关闭（答对）
    """
    options = get_option_positions(ocr_results)
    if not options:
        return True  # 没识别到选项，当作无弹窗

    n = len(options)
    letters = [o[0] for o in options]
    qtype = detect_quiz_popup(ocr_results)
    print(f"  [答题] 题型={qtype}, 选项数={n}, 选项={letters}")

    for combo in generate_option_combinations(n):
        combo_letters = [options[i][0] for i in combo]
        print(f"    → 尝试组合: {combo_letters}")

        # 点击选中的选项
        for i in combo:
            letter, (cx, cy) = options[i]
            tap(cx, cy)
            time.sleep(0.4)

        # 找提交按钮并点击
        time.sleep(0.6)
        img = screenshot_to_cv()
        new_ocr = ocr_image(img)
        submit = get_submit_button(new_ocr)
        if submit:
            sx, sy = submit
            tap(sx, sy)
            print(f"    点击提交 @({int(sx)},{int(sy)})")
        else:
            print("    ⚠ 未找到提交按钮，尝试按返回或跳过")
        time.sleep(2.0)

        # 判断弹窗是否重新弹出（重新弹出 = 错）
        check_img = screenshot_to_cv()
        check_ocr = ocr_image(check_img)
        if detect_quiz_popup(check_ocr) is None:
            print(f"    ✅ 组合 {combo_letters} 通过，弹窗关闭")
            return True
        else:
            print(f"    ❌ 组合 {combo_letters} 错误，弹窗重弹，继续")

    print("  ⚠ 所有组合都失败")
    return False


# ============================================================
# 新增：控件树解析 / 圆点颜色采样 / 播放器操作
# ============================================================

def ui_nodes(retries=2):
    """
    导出并解析当前界面的控件树（uiautomator dump）。
    返回 [dict]，每项含 text / cls / x0 y0 x1 y1 / cx cy / clickable。
    比 OCR 精确得多，学习通的活动页和详情页都能读到。
    """
    local = os.path.join(config.SCREENSHOT_DIR, "ui_dump.xml")
    os.makedirs(config.SCREENSHOT_DIR, exist_ok=True)
    for attempt in range(retries + 1):
        # 某些 ROM（小米 HyperOS 等）默认 dump 偶尔会失败，换 --compressed 再试
        args = ["shell", "uiautomator", "dump", "/sdcard/ui_dump.xml"]
        if attempt % 2 == 1:
            args = ["shell", "uiautomator", "dump", "--compressed", "/sdcard/ui_dump.xml"]
        out = run_adb(*args, timeout=25)
        if "dumped" not in (out or "").lower():
            time.sleep(0.8)
            continue
        # 优先 pull 到本地；pull 失败（部分模拟器共享目录异常）直接用 exec-out cat 读出来
        tree = None
        run_adb("pull", "/sdcard/ui_dump.xml", local, timeout=25)
        try:
            tree = ET.parse(local)
        except Exception:
            xml_text = run_adb("exec-out", "cat", "/sdcard/ui_dump.xml", timeout=25)
            if xml_text and "<hierarchy" in xml_text:
                try:
                    tree = ET.ElementTree(ET.fromstring(xml_text[xml_text.find("<"):]))
                except Exception:
                    tree = None
        if tree is None:
            time.sleep(0.8)
            continue
        nodes = []
        for n in tree.getroot().iter("node"):
            m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", n.get("bounds", ""))
            if not m:
                continue
            x0, y0, x1, y1 = (int(v) for v in m.groups())
            if x1 <= x0 or y1 <= y0:
                continue
            nodes.append({
                "text": (n.get("text") or n.get("content-desc") or "").strip(),
                "desc": (n.get("content-desc") or "").strip(),
                "res_id": (n.get("resource-id") or ""),
                "cls": (n.get("class") or "").split(".")[-1],
                "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                "cx": (x0 + x1) // 2, "cy": (y0 + y1) // 2,
                "clickable": n.get("clickable") == "true",
                "selected": n.get("selected") == "true",
            })
        global _LAST_ERR
        _LAST_ERR = ""
        return nodes
    return []


def _hsv_color(hsv, mask):
    """按掩码内高饱和像素的平均色相判断圆点颜色"""
    hue = float(hsv[:, :, 0][mask].mean())
    lo, hi = config.DOT_ORANGE_H
    if lo <= hue <= hi:
        return "orange"
    lo, hi = config.DOT_GREEN_H
    if lo <= hue <= hi:
        return "green"
    return "other"


def sample_dot_color(img, cy, box=None, row_cx=None):
    """
    在章节行左侧采样圆点颜色。
    返回 'orange'（有任务点要做）/ 'green'（已完成）/ 'none'（灰点，无任务点）

    三层取色，越靠前越准：
    1. box：控件树里同一行 tv_icon（圆圈本身）的 bounds。模拟器/高分屏/横屏小窗
       里学习通左边距和手机完全不同，按比例猜 x 经常猜空，直接用控件坐标最稳。
    2. 固定窄窗（按 1080x2400 校准）
    3. 兜底：行左侧更宽区域（最多到标题中心 / 0.45w），上下限制在半行内
    """
    if img is None:
        return "none"
    h, w = img.shape[:2]

    # 1) 圆点控件边界
    if box:
        bx0, by0, bx1, by1 = box
        if 0 <= bx0 < bx1 <= w and 0 <= by0 < by1 <= h:
            pad = max(4, (bx1 - bx0) // 4)
            x0, x1 = max(0, bx0 - pad), min(w, bx1 + pad)
            y0, y1 = max(0, by0 - pad), min(h, by1 + pad)
            patch = img[y0:y1, x0:x1]
            if patch.size:
                hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
                mask = ((hsv[:, :, 1] > config.DOT_SAT_MIN) &
                        (hsv[:, :, 2] > config.DOT_VAL_MIN))
                # 圆圈里有白色数字，彩色像素比整圆小些，30 个就够判色
                if int(mask.sum()) >= 30:
                    return _hsv_color(hsv, mask)

    x0 = int(w * config.DOT_ROI_X_RATIO[0])
    x1 = int(w * config.DOT_ROI_X_RATIO[1])
    half = max(int(h * config.DOT_ROI_HALF_H_RATIO), 24)
    y0, y1 = max(0, cy - half), min(h, cy + half)
    patch = img[y0:y1, x0:x1]
    if patch.size:
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        mask = (hsv[:, :, 1] > config.DOT_SAT_MIN) & (hsv[:, :, 2] > config.DOT_VAL_MIN)
        if int(mask.sum()) >= config.DOT_MIN_PIXELS:
            return _hsv_color(hsv, mask)

    # 兜底：行左侧 0 ~ 0.32w（若标题中心更靠右则放宽到标题中心，最多 0.45w）
    wide_x1 = int(w * 0.32)
    if row_cx:
        wide_x1 = max(wide_x1, min(int(w * 0.45), int(row_cx)))
    wide_x1 = min(wide_x1, w)
    wide_half = max(half, int(h * 0.030))
    wy0, wy1 = max(0, cy - wide_half), min(h, cy + wide_half)
    wide = img[wy0:wy1, 0:wide_x1]
    if wide.size:
        hsv = cv2.cvtColor(wide, cv2.COLOR_BGR2HSV)
        mask = (hsv[:, :, 1] > config.DOT_SAT_MIN) & (hsv[:, :, 2] > config.DOT_VAL_MIN)
        if int(mask.sum()) >= config.DOT_MIN_PIXELS:
            return _hsv_color(hsv, mask)
    return "none"


def screen_wh():
    """当前屏幕实际宽高（随横竖屏变化），返回 (w, h)"""
    img = screenshot_to_cv()
    if img is None:
        return get_resolution()
    h, w = img.shape[:2]
    return w, h


def tap_ratio(xr, yr):
    """按比例点击当前屏幕"""
    w, h = screen_wh()
    tap(int(w * xr), int(h * yr))


def read_clock(texts):
    """
    从一组文本里解析播放时间，支持 mm:ss、h:mm:ss，以及超过 99 分钟时
    有些播放器显示成「105:48」（三位数当分钟）。
    OCR 常把数字认错，这里先做纠错再解析；全角冒号也兼容。
    返回 [(秒数, 原文), ...]
    """
    out = []
    for t in texts:
        t = (t or "").strip().upper().replace("：", ":")
        t = (t.replace("T", "1").replace("I", "1").replace("L", "1")
              .replace("|", "1").replace("O", "0").replace("B", "8")
              .replace("S", "5").replace("Z", "2"))
        m = re.fullmatch(r"(\d{1,3}):(\d{2})(?::(\d{2}))?", t)
        if not m:
            continue
        if m.group(3) is None:
            sec = int(m.group(1)) * 60 + int(m.group(2))
        else:
            sec = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
        if sec >= 0:
            out.append((sec, t))
    return out


def parse_clock_pairs(ocr_results):
    """
    从 OCR 结果里取播放进度 (当前秒, 总秒)。
    播放器横屏时：左下为当前时间、右下为总时长。
    返回 (cur, total) 或 None
    """
    items = []
    for (text, conf, cx, cy) in ocr_results:
        for sec, raw in read_clock([text]):
            items.append((sec, cx, cy))
    if len(items) < 2:
        return None
    items.sort(key=lambda x: x[1])          # 按 x 坐标：左=当前，右=总
    cur = items[0][0]
    total = max(x[0] for x in items)
    if total <= 0 or cur > total + 5:
        return None
    return cur, total
