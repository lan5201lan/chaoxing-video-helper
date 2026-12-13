# -*- coding: utf-8 -*-
"""
学习通(超星) 自动刷课 - 按任务点驱动

规则（按用户要求）：
1. 章节列表里**只做橙点章节**：橙点=有未完成任务点，绿点=已完成，灰点=没有任务点
2. 进入章节后逐个处理未完成任务点：
   - 视频：点播放 -> 尝试切 2 倍速 -> 看到结尾 -> 返回
   - 课件(PPT/PDF/Word)：点开 -> 停留 10 秒 -> 返回
   - 测验/作业/讨论：**绝对不做题**，一律跳过
3. 视频播完立刻进入下一个任务点；任务点变绿有服务端延迟，不去等它、也不重播

判定依据全部来自实测（vivo V2162A / 1080x2400）：
   橙点 H=16 S=181 V=255，绿点 H=77 S=246 V=208，灰点无高饱和像素
"""
import hashlib
import os
import re
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cv2

import adb_utils as adb
import config


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


# ---------------------------------------------------------------
# 进度记录
# ---------------------------------------------------------------

def load_progress(path=None):
    path = path or config.PROGRESS_FILE
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return set(line.strip() for line in f if line.strip())
    return set()


def save_progress(done, path=None):
    path = path or config.PROGRESS_FILE
    with open(path, "w", encoding="utf-8") as f:
        for num in sorted(done):
            f.write(num + "\n")


# ---------------------------------------------------------------
# 课程识别 / 按课程隔离的进度文件
#
# 为什么要按课程分开：不同课程的章节编号都是 1.1、2.1、3.1…
# 如果共用一份 progress.txt，换课后新课程的 1.1 会被当成
# 「已刷过」直接跳过，导致整门课漏刷。
# ---------------------------------------------------------------

TITLE_BAR_SKIP = {
    "返回按钮", "返回", "客服", "任务", "知识图谱", "章节",
    "更多", "资料", "讨论", "考试", "作业", "通知", "首页",
}


def detect_course_name(nodes):
    """
    从章节列表页的标题栏读课程名。
    实测：标题栏在最上方（y≈127），同排还有「返回按钮」「客服」，
    课程名是这一排最长的那段文字。
    """
    cands = []
    for n in nodes:
        t = n["text"]
        if not t or t in TITLE_BAR_SKIP:
            continue
        if n["y0"] > 200:                       # 只看标题栏
            continue
        if re.fullmatch(config.SECTION_NUM_RE, t):
            continue
        cands.append((len(t), t))
    if not cands:
        return None
    return max(cands)[1]


def safe_filename(name):
    return re.sub(r'[\\/:*?"<>|\s]+', "_", name or "").strip("_")[:60]


def course_key(course):
    """
    课程身份指纹：直接拿标题原文算哈希，**不做任何规整**。
    标题哪怕只改一个字（甚至只多一个空格），指纹就完全不同，
    对应的进度文件也就不是同一份 —— 等于一门新课程，从零开始跑。
    """
    return hashlib.md5((course or "").encode("utf-8")).hexdigest()[:8]


def progress_path_for(course):
    """
    每门课一个进度文件；认不出课程名时退回旧的单一文件。

    文件名 = progress_{可读标题}_{标题哈希}.txt
    - 可读部分方便你肉眼认课；
    - 哈希部分保证「标题改一个字 = 另一门课」：
      原来的文件名只由 safe_filename 生成，遇到「1」和「l」、「（1）」和「(1)」、
      空格和逗号这类差异，会被清洗成同一个名字，两份进度互相顶掉。
    """
    if not course:
        return config.PROGRESS_FILE
    base = os.path.dirname(config.PROGRESS_FILE)
    return os.path.join(base, "progress_%s_%s.txt" % (safe_filename(course), course_key(course)))


def adopt_legacy_progress(course, path):
    """
    第一次用新命名规则时，把老文件 progress_课程名.txt 改名接管过来，
    免得已经刷过的课被当成全新的再扫一遍。只接管、不合并。
    """
    if not course or os.path.exists(path):
        return False
    legacy = os.path.join(os.path.dirname(config.PROGRESS_FILE),
                          "progress_%s.txt" % safe_filename(course))
    if not os.path.exists(legacy):
        return False
    try:
        os.replace(legacy, path)
    except OSError:
        return False
    log(f"   ↺ 接手旧进度文件：{os.path.basename(legacy)} → {os.path.basename(path)}")
    return True


def sec_key(num):
    return tuple(int(x) for x in num.split("."))


# ---------------------------------------------------------------
# 章节列表
# ---------------------------------------------------------------

def is_list_page(nodes):
    """
    判定是否在课程的「章节」列表页。
    光看章节编号不保险：学习通首页的推荐卡片里有「1.73」「1.81」
    这类评分/人数，同样能被 SECTION_NUM_RE 匹配到，会把首页当成章节页，
    接着按那些坐标去点击就是瞎点（实测过）。
    所以再加一道：课程页有「任务 / 知识图谱 / 章节」标签栏。
    """
    cnt = sum(1 for n in nodes if re.fullmatch(config.SECTION_NUM_RE, n["text"]))
    if cnt < 2:
        return False
    if any(n["text"] in ("章节", "任务", "知识图谱") for n in nodes):
        return True
    # 少数版本没有这排标签，这时要求章节数量明显多于首页的偶发数字
    return cnt >= 4


def scan_sections(img, nodes):
    """扫描当前屏可见的章节，附带圆点颜色"""
    secs = []
    for n in nodes:
        if not re.fullmatch(config.SECTION_NUM_RE, n["text"]):
            continue
        color = adb.sample_dot_color(img, n["cy"])
        secs.append({"num": n["text"], "cx": n["cx"], "cy": n["cy"], "color": color})
    secs.sort(key=lambda s: s["cy"])
    return secs


def pick_target(secs, done):
    """挑一个橙点且尚未刷过的章节，优先编号小的"""
    cands = [s for s in secs if s["color"] == "orange" and s["num"] not in done]
    if not cands:
        return None
    cands.sort(key=lambda s: sec_key(s["num"]))
    return cands[0]


def find_next_target(done, max_scroll=40):
    """
    在当前课程的章节列表里找下一个要做的橙点章节。
    先滑回顶部再一屏一屏往下找；滚到底（屏幕内容不再变化）才认定刷完。
    返回章节 dict，或 None 表示没有待做章节。
    """
    scroll_to_top()
    prev = None
    for _ in range(max_scroll):
        nodes = adb.ui_nodes()
        if not is_list_page(nodes):
            return None
        img = adb.screenshot_to_cv()
        secs = scan_sections(img, nodes)
        orange = [s for s in secs if s["color"] == "orange"]
        green = [s for s in secs if s["color"] == "green"]
        log(f"本屏章节 {len(secs)} 个：橙 {len(orange)} 绿 {len(green)}")
        target = pick_target(secs, done)
        if target:
            return target
        nums = tuple(sorted((s["num"] for s in secs), key=sec_key))
        if prev is not None and nums == prev:
            log("🎉 已滚到底且没有橙点章节，本课程全部刷完了")
            return None
        prev = nums
        log("本屏没有待做章节，向下滚动...")
        scroll_list()
    log("⚠ 滚动次数用尽，先停下（可重新启动接着刷）")
    return None


def scroll_list():
    """向下滚动章节列表"""
    w, h = adb.screen_wh()
    adb.swipe(w // 2, int(h * 0.78), w // 2, int(h * 0.30), duration=600)
    time.sleep(1.8)


def scroll_to_top(max_swipes=10):
    """
    把章节列表滑回顶部再扫描。
    不这么做的后果实测过：处理完 1.3 后为找任务点连续下滑 3 屏，
    列表停在中间，2.1~2.3 被滚出屏幕后直接跳去 3.1，整段漏刷。
    """
    prev = None
    for _ in range(max_swipes):
        nodes = adb.ui_nodes()
        nums = [n["text"] for n in nodes if re.fullmatch(config.SECTION_NUM_RE, n["text"])]
        if not nums:
            return False
        first = min(nums, key=sec_key)
        if prev is not None and first == prev:
            return True                      # 再滑也不变，已经到顶
        prev = first
        w, h = adb.screen_wh()
        adb.swipe(w // 2, int(h * 0.30), w // 2, int(h * 0.78), duration=500)
        time.sleep(1.3)
    return False


def _in_chaoxing():
    """当前前台是不是学习通"""
    out = adb.run_adb("shell", "dumpsys", "activity", "activities", timeout=20) or ""
    return "com.chaoxing.mobile" in out


def back_to_list(max_try=4):
    """
    回到章节列表页。
    实测坑：无脑连按返回会把 App 按出前台，越退越远，之前在这白等了 10 分钟。
    改成：按一次查一次，发现被按出 App 就把它拉回前台。
    """
    for _ in range(max_try):
        if is_list_page(adb.ui_nodes()):
            return True
        log("  返回上一层...")
        adb.key_back()
        time.sleep(1.8)

    nodes = adb.ui_nodes()
    if is_list_page(nodes):
        return True

    if not _in_chaoxing():
        log("  已退到学习通外面，拉回前台...")
        adb.run_adb("shell", "monkey", "-p", "com.chaoxing.mobile",
                    "-c", "android.intent.category.LAUNCHER", "1", timeout=25)
        time.sleep(4)
        if is_list_page(adb.ui_nodes()):
            return True

    # 试试点底部的「章节」标签回到章节目录
    for n in nodes:
        if n["text"] in ("章节", "目录") and n["clickable"]:
            log(f"  点击「{n['text']}」标签...")
            adb.tap(n["cx"], n["cy"])
            time.sleep(3)
            if is_list_page(adb.ui_nodes()):
                return True
            break
    return False


# ---------------------------------------------------------------
# 详情页：任务点识别
# ---------------------------------------------------------------

def classify_task(nodes, label):
    """
    判断某个未完成任务点（label）下面是什么类型
    返回 ('video'|'doc'|'skip'|'unknown', 目标节点)
    """
    below = [n for n in nodes if n["y0"] > label["y1"]]
    limit_y = label["y1"] + 1500
    for n in below:
        if n["cls"] == "TextView" and n["text"] in (
                config.TASK_LABEL_UNDONE, config.TASK_LABEL_DONE):
            if n["y0"] < limit_y:
                limit_y = n["y0"]
            break
    area = [n for n in below if n["y0"] < limit_y]

    for n in area:
        if n["cls"] == "Button" and "播放" in n["text"]:
            return "video", n
    for n in area:
        t = (n["text"] or "").lower()
        if t and t.endswith(tuple(e.lower() for e in config.DOC_EXTS)):
            return "doc", n
    for n in area:
        if any(k in (n["text"] or "") for k in config.SKIP_TASK_KEYWORDS):
            return "skip", n
    return "unknown", None


def find_undone(nodes):
    """找出所有「未完成」任务点的标签节点"""
    return [n for n in nodes
            if n["cls"] == "TextView" and n["text"] == config.TASK_LABEL_UNDONE]


# ---------------------------------------------------------------
# 播放器：倍速 + 等待播完
# ---------------------------------------------------------------

def controls_visible(img):
    """
    判断播放器控件是否显示。
    只盯左下角时间文字那一小块，阈值调高，避免被视频画面里的白色内容骗到。
    """
    if img is None:
        return False
    h, w = img.shape[:2]
    roi = img[int(h * 0.875):int(h * 0.935), int(w * 0.065):int(w * 0.115)]
    if roi.size == 0:
        return False
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    return int((gray > 200).sum()) > 150


def wake_controls(max_try=4):
    """点画面把控件唤出来，直到左下角真的出现时间文字"""
    for _ in range(max_try):
        if controls_visible(adb.screenshot_to_cv()):
            return True
        adb.tap_ratio(0.5, 0.35)
        time.sleep(1.2)
    return controls_visible(adb.screenshot_to_cv())


def _speed_key(text):
    """把 "2x" / "2X" / "2.0x" 统一成 "2"，方便匹配档位"""
    t = (text or "").strip().lower().replace("×", "x").replace("x", "")
    return t.replace(" ", "")


def read_speed_menu(img):
    """
    读弹出的倍速菜单，返回 {档位: (屏幕cx, 屏幕cy)}。
    实测菜单 5 项 OCR 全部能认出来，所以按文字点，比记坐标可靠得多。
    """
    found = {}
    for text, cx, cy in _ocr_region(img, SPEED_MENU_REGION):
        k = _speed_key(text)
        for name in config.SPEED_MENU_RATIO:
            if k == _speed_key(name) and name not in found:
                found[name] = (cx, cy)
                break
    return found


def set_speed(name):
    """
    切换倍速。
    实测两个坑：
      1. 必须先点一下画面让控件「激活」，直接点右下角倍速是没反应的；
      2. 换新视频时播放器布局可能和上一节不同，固定坐标会点空 —— 所以改成
         先用 OCR 找到"倍速"两个字再点，菜单出来后也按文字点选项。
    """
    if name not in config.SPEED_MENU_RATIO:
        return False
    wake_controls()
    log(f"  尝试切换到 {name}")

    for _ in range(3):
        img = adb.screenshot_to_cv()
        btn = None
        for text, cx, cy in _ocr_region(img, SPEED_BTN_REGION):
            if "倍速" in text:
                btn = (cx, cy)
                break
        if btn:
            adb.tap(int(btn[0]), int(btn[1]))
        else:
            adb.tap_ratio(*config.PLAYER_SPEED_BTN_RATIO)
        time.sleep(1.5)

        menu = read_speed_menu(adb.screenshot_to_cv())
        if len(menu) >= 3:
            if name in menu:
                adb.tap(int(menu[name][0]), int(menu[name][1]))
            else:
                adb.tap_ratio(*config.SPEED_MENU_RATIO[name])
            time.sleep(1.3)
            return True

        adb.tap_ratio(0.5, 0.35)      # 控件被隐藏了，唤出来再试
        time.sleep(1.0)

    log("  ⚠ 倍速菜单没弹出来")
    return False


# 播放器时间文字位置（相对横屏宽高）。实测要点：
#  1. 上下必须留出留白，裁得太贴边 OCR 直接识别失败
#  2. 右下角总时长和"倍速"按钮是上下叠着放的，所以纵向范围要卡在按钮之上
TIME_LEFT_REGION = (0.030, 0.140, 0.790, 0.860)    # 左下：当前播放时间
TIME_RIGHT_REGION = (0.875, 0.990, 0.790, 0.860)   # 右下：视频总时长
SPEED_BTN_REGION = (0.900, 0.999, 0.880, 0.960)    # 右下角"倍速"按钮
SPEED_MENU_REGION = (0.780, 0.990, 0.020, 0.980)   # 点开后弹出的竖排倍速菜单


def _ocr_region(img, rect, scale=2):
    """在指定区域做 OCR，返回 [(文本, 屏幕cx, 屏幕cy)]"""
    h, w = img.shape[:2]
    x0, x1, y0, y1 = rect
    ox, oy = int(w * x0), int(h * y0)
    crop = img[oy:int(h * y1), ox:int(w * x1)]
    if crop.size == 0:
        return []
    big = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    return [(t, ox + cx / scale, oy + cy / scale)
            for t, _c, cx, cy in adb.ocr_image(big)]


def _read_clock_region(img, rect):
    """
    在指定区域里读一个时间值。
    OCR 经常把一个时间拆成 "57:" + ":11" 两段，要把同一行的碎片拼回去再解析。
    """
    items = _ocr_region(img, rect)
    if not items:
        return None
    lines = []
    for text, cx, cy in sorted(items, key=lambda t: t[1]):
        for ln in lines:
            if abs(ln["cy"] - cy) <= 24:
                ln["parts"].append(text)
                break
        else:
            lines.append({"cy": cy, "parts": [text]})
    for ln in lines:
        clocks = adb.read_clock(["".join(ln["parts"])])
        if clocks:
            return clocks[0][0]
    return None


def _ocr_progress(img):
    """读 (当前时间, 总时长)。左边是当前、右边是总，各自独立读，互不干扰。"""
    cur = _read_clock_region(img, TIME_LEFT_REGION)
    total = _read_clock_region(img, TIME_RIGHT_REGION)
    if cur is not None and total is not None and total < cur:
        total = None
    return cur, total


def read_progress(retry=4):
    """
    读播放器时间。读不到就点一下画面把控件唤出来再读。
    播放器的控件会自动隐藏，所以必须带重试。
    """
    for _ in range(retry):
        img = adb.screenshot_to_cv()
        if img is None:
            time.sleep(1)
            continue
        cur, total = _ocr_progress(img)
        if cur is not None:
            return cur, total
        adb.tap_ratio(0.5, 0.35)
        time.sleep(1.3)
    return None, None


def handle_quiz_and_decide(ocr):
    """
    检测到答题弹窗时：**不做题**。
    只尝试关闭，关不掉就返回 False 表示放弃这个视频。
    """
    qtype = adb.detect_quiz_popup(ocr)
    if qtype is None:
        return True
    log(f"  ⚠ 出现答题弹窗（{qtype}），按要求不做题，尝试关闭")
    for t, conf, cx, cy in ocr:
        if t.strip() in ("关闭", "×", "X", "跳过", "不用了"):
            adb.tap(cx, cy)
            time.sleep(1.5)
            break
    return False


def wait_video_done():
    """等视频播完，返回 True 表示正常结束"""
    start = time.time()
    log("  等待视频播放完成...")
    last_cur, stall = None, 0
    while time.time() - start < config.VIDEO_MAX_WAIT:
        # 播放器自己退出了（变回竖屏）也算播完
        w, h = adb.screen_wh()
        if w < h:
            log("  播放器已自动退出，按播完处理")
            return True

        img = adb.screenshot_to_cv()
        if img is not None:
            if not handle_quiz_and_decide(adb.ocr_image(img)):
                return False

        cur, total = read_progress()
        if cur is not None and total is not None:
            left = total - cur
            log(f"  进度 {cur}s/{total}s（剩余 {left}s）")
            if left <= config.VIDEO_END_MARGIN:
                log("  ✅ 视频已播到结尾")
                time.sleep(2)
                return True
        elif cur is not None:
            log(f"  进度 {cur}s/未知（总时长没读到）")
        else:
            log("  读不到进度，继续等")

        # 兜底：总时长读不到时，当前时间连续几次不前进，就当已经播完
        if cur is not None and cur == last_cur:
            stall += 1
            if stall >= 3:
                log("  ✅ 进度连续 3 次不前进，按播完处理")
                return True
        else:
            stall = 0
        last_cur = cur
        time.sleep(config.VIDEO_POLL_INTERVAL)
    log("  ⚠ 等待超时")
    return False


def exit_player():
    """退出横屏播放器（先唤出控件，再点左上返回；不行就按返回键兜底）"""
    wake_controls()
    adb.tap_ratio(*config.PLAYER_BACK_RATIO)
    time.sleep(2.5)
    w, h = adb.screen_wh()
    if w > h:
        adb.key_back()
        time.sleep(2.0)


def apply_speed(name):
    """
    设置倍速并**实测验证**。
    进入播放器时视频往往还在缓冲，此时设倍速会被冲掉，所以要反复试
    并真的测一下「视频推进 / 真实时间」确认生效。
    """
    for attempt in range(3):
        set_speed(name)
        time.sleep(1.0)
        before, _total = read_progress()
        if before is None:
            time.sleep(2)
            continue
        t0 = time.time()
        time.sleep(9)
        after, _t2 = read_progress()
        if after is None:
            continue
        rate = (after - before) / max(1.0, time.time() - t0)
        log(f"  实测倍速 ≈ {rate:.2f}x")
        if name == config.FALLBACK_SPEED:
            return rate <= 1.4
        if rate >= 1.5:
            return True
        log("  ⚠ 倍速没吃上，再来一次")
    return False


def play_video(btn, speed=None):
    """播放一个视频任务点"""
    speed = speed or config.TARGET_SPEED
    adb.tap(btn["cx"], btn["cy"])
    time.sleep(3.5)

    for _ in range(10):
        w, h = adb.screen_wh()
        if w > h:
            break
        time.sleep(1.5)
    else:
        log("  ⚠ 没能进入横屏播放")
        return False

    log("  已进入播放器，等视频真正开始播放...")
    for _ in range(16):
        cur, total = read_progress()
        if cur is not None:
            log(f"  视频已开始：{cur}s/{total if total else '?'}s")
            break
        time.sleep(1.5)

    apply_speed(speed)
    ok = wait_video_done()
    exit_player()
    return ok


def open_doc(node):
    """打开课件停留一会儿再退出"""
    adb.tap(node["cx"], node["cy"])
    log(f"  打开课件，停留 {config.DOC_STAY_SECONDS}s")
    time.sleep(config.DOC_LOAD_SECONDS)
    time.sleep(config.DOC_STAY_SECONDS)
    adb.key_back()
    time.sleep(2.5)


# ---------------------------------------------------------------
# 章节处理
# ---------------------------------------------------------------

def _fp(label, nodes):
    """任务点指纹（按屏幕上位置估），用来记住哪些任务点已经处理过，避免反复重播"""
    return label["y0"] // 60


def process_chapter(num, done_set):
    """
    处理一个章节：把里面所有未完成任务点做完。

    重要：任务点变绿在服务端可能有延迟，所以**播完就走，不等它变绿、也不重播**。
    但要用指纹记住处理过的，否则同一个任务点会被反复重播。
    """
    state = {}          # 指纹 -> 已尝试次数（>=2 表示不再碰）
    scroll_tries = 0

    for _round in range(80):
        nodes = adb.ui_nodes()
        if not nodes:
            time.sleep(1.5)
            continue

        undone = find_undone(nodes)
        cand = [n for n in undone if state.get(_fp(n, nodes), 0) < 2]
        if not cand:
            if scroll_tries < 3:
                scroll_tries += 1
                log("  当前屏没有待做任务点，向下找...")
                scroll_list()
                continue
            log("  ✅ 本章任务点都处理过了")
            return True

        scroll_tries = 0
        label = cand[0]
        fp = _fp(label, nodes)
        kind, target = classify_task(nodes, label)

        if kind == "skip":
            log("  ⏭ 测验/作业类任务点，按要求不做题，跳过")
            state[fp] = 2
            continue
        if kind == "unknown":
            log("  ⚠ 认不出任务点类型，跳过")
            state[fp] = 2
            continue

        state[fp] = state.get(fp, 0) + 1

        if kind == "video":
            log(f"  ▶ 处理视频任务点（第 {state[fp]} 次）")
            if play_video(target, config.TARGET_SPEED):
                state[fp] = 99          # 播完了，本节不再碰它
                log("  ✅ 视频播完，继续下一个任务点")
            else:
                log("  ⚠ 视频没播成，稍后重试一次")
        elif kind == "doc":
            open_doc(target)
            state[fp] = 99
            log("  ✅ 课件停留完成，继续")

        time.sleep(1.2)

    log("  ⚠ 本章处理轮数用尽")
    return False


# ---------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------

def main():
    log("=" * 54)
    log("学习通 自动刷课（只做橙点任务点，绝不做题）")
    log("=" * 54)

    devices = adb.get_devices()
    if not devices:
        log("未检测到设备，尝试连接模拟器...")
        ser = adb.auto_connect_emulator()
        if not ser:
            log("❌ 没有可用设备，请连接手机并开启 USB 调试")
            sys.exit(1)
        devices = [ser]
    log(f"✅ 设备: {devices[0]}")
    log(f"📐 分辨率: {adb.get_resolution()}")

    log("初始化 OCR（首次会下载模型）...")
    adb.get_reader()
    log("✅ OCR 就绪")

    log("-" * 54)
    log("请确保手机停在【章节列表页】，脚本会自动接管")
    log("-" * 54)
    time.sleep(2)

    done = set()
    course_name = None
    prog_path = config.PROGRESS_FILE
    no_title_warned = False

    chapter_count = 0

    try:
        while True:
            nodes = adb.ui_nodes()
            if not is_list_page(nodes):
                log("当前不在章节列表页，正在返回...")
                if not back_to_list():
                    log("⚠ 无法回到列表页，请手动切到章节列表")
                    time.sleep(6)
                continue

            # 课程识别：首次读课程名；运行中手动换课也能自动切换进度文件
            cur_course = detect_course_name(nodes)
            if cur_course and cur_course != course_name:
                old = course_name
                course_name = cur_course
                prog_path = progress_path_for(course_name)
                # 旧版单一的 progress.txt 不再沿用：换课后编号会撞车，
                # 硬猜它属于哪门课会把新课程的 1.1 误判成已刷。
                # 已完成的章节本来就是绿点，本来就会被跳过，不迁移也不影响正确性。
                adopt_legacy_progress(course_name, prog_path)
                done = load_progress(prog_path)
                if old:
                    log(f"📚 检测到课程切换：{old} → {course_name}")
                else:
                    log(f"📚 当前课程：{course_name}")
                log(f"   进度文件：{os.path.basename(prog_path)}"
                    f"（标题逐字比对，改一个字就算新课程）")
                if done:
                    log(f"   该课程历史进度 {len(done)} 节: {sorted(done, key=sec_key)}")
                no_title_warned = False
            elif cur_course is None and course_name and not no_title_warned:
                log("⚠ 这一屏读不到课程标题，暂用上一门课的进度；"
                    "若刚手动换课，请等标题栏加载出来")
                no_title_warned = True

            # 先回顶部再逐屏向下找下一个橙点章节。
            # 不回顶 + 限次数（原来"连滚 8 屏就收工"）会漏：章节多的课
            # 一屏 8 节，滚 8 屏就到顶，后面的章节永远轮不到。
            target = find_next_target(done)
            if not target:
                break

            log(f"➡ 进入章节 {target['num']}（橙点）")
            adb.tap(target["cx"], target["cy"])
            time.sleep(3.5)

            ok = process_chapter(target["num"], done)
            back_to_list()

            done.add(target["num"])
            save_progress(done, prog_path)
            if ok:
                chapter_count += 1
                log(f"🎉 第 {chapter_count} 节完成（{target['num']}），累计 {len(done)} 节")
            else:
                log(f"⚠ {target['num']} 未完全做完，先记下避免卡死")
            time.sleep(2)

    except KeyboardInterrupt:
        log("\n⚠ 用户中断")
        save_progress(done, prog_path)
        log(f"本次完成 {chapter_count} 节，累计 {len(done)} 节")
        sys.exit(0)


if __name__ == "__main__":
    main()
