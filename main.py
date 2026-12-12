# -*- coding: utf-8 -*-
"""
学习通(超星) 自动刷课 - 按任务点驱动

规则（按用户要求）：
1. 章节列表里**只做橙点章节**：橙点=有未完成任务点，绿点=已完成，灰点=没有任务点
2. 进入章节后逐个处理未完成任务点：
   - 视频：点播放 -> 尝试切 2 倍速 -> 看到结尾 -> 返回
   - 课件(PPT/PDF/Word)：点开 -> 停留 10 秒 -> 返回
   - 测验/作业/讨论：**绝对不做题**，一律跳过
3. 视频若因 2 倍速导致任务点没变绿，自动用 1 倍速重播一次

判定依据全部来自实测（vivo V2162A / 1080x2400）：
   橙点 H=16 S=181 V=255，绿点 H=77 S=246 V=208，灰点无高饱和像素
"""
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

def load_progress():
    if os.path.exists(config.PROGRESS_FILE):
        with open(config.PROGRESS_FILE, "r", encoding="utf-8") as f:
            return set(line.strip() for line in f if line.strip())
    return set()


def save_progress(done):
    with open(config.PROGRESS_FILE, "w", encoding="utf-8") as f:
        for num in sorted(done):
            f.write(num + "\n")


def sec_key(num):
    return tuple(int(x) for x in num.split("."))


# ---------------------------------------------------------------
# 章节列表
# ---------------------------------------------------------------

def is_list_page(nodes):
    """出现 2 个以上章节编号，判定为章节列表页"""
    cnt = sum(1 for n in nodes if re.fullmatch(config.SECTION_NUM_RE, n["text"]))
    return cnt >= 2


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


def scroll_list():
    """向下滚动章节列表"""
    w, h = adb.screen_wh()
    adb.swipe(w // 2, int(h * 0.78), w // 2, int(h * 0.30), duration=600)
    time.sleep(1.8)


def back_to_list(max_try=6):
    """一路返回，直到回到章节列表页"""
    for _ in range(max_try):
        nodes = adb.ui_nodes()
        if is_list_page(nodes):
            return True
        log("  返回上一层...")
        adb.key_back()
        time.sleep(2.0)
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


def set_speed(name):
    """
    切换倍速。
    实测：必须先点一下画面让控件「激活」，才能点中右下角的倍速按钮；
    直接点倍速按钮是没反应的。
    """
    if name not in config.SPEED_MENU_RATIO:
        return False
    for _ in range(3):
        adb.tap_ratio(0.5, 0.35)
        time.sleep(0.9)
        if controls_visible(adb.screenshot_to_cv()):
            break
    log(f"  尝试切换到 {name}")
    adb.tap_ratio(*config.PLAYER_SPEED_BTN_RATIO)
    time.sleep(1.6)
    adb.tap_ratio(*config.SPEED_MENU_RATIO[name])
    time.sleep(1.5)
    return True


def _ocr_progress(img):
    """
    对一张横屏截图读进度：左侧=当前时间，右侧=总时长。
    小图 OCR 容易认错（1 被认成 T），所以放大 2 倍再识别。
    """
    h, w = img.shape[:2]
    left = img[int(h * 0.82):h, 0:int(w * 0.22)]
    right = img[int(h * 0.82):h, int(w * 0.80):w]
    cur = total = None
    for crop, is_left in ((left, True), (right, False)):
        if crop.size == 0:
            continue
        big = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        clocks = adb.read_clock([t[0] for t in adb.ocr_image(big)])
        if not clocks:
            continue
        val = max(c[0] for c in clocks)
        if is_left:
            cur = val
        else:
            total = val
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
    while time.time() - start < config.VIDEO_MAX_WAIT:
        # 播放器自己退出了（变回竖屏）也算播完
        w, h = adb.screen_wh()
        if w < h:
            log("  播放器已自动退出，按播完处理")
            return True

        img = adb.screenshot_to_cv()
        if img is not None:
            ocr = adb.ocr_image(img)
            if not handle_quiz_and_decide(ocr):
                return False

        cur, total = read_progress()
        # 必须同时拿到当前时间和总时长，且总时长大于当前时间，才敢判断
        if cur is not None and total is not None and total > cur:
            left = total - cur
            log(f"  进度 {cur}s/{total}s（剩余 {left}s）")
            if left <= config.VIDEO_END_MARGIN:
                log("  ✅ 视频已播到结尾")
                time.sleep(2)
                return True
        else:
            log(f"  读不到完整进度（cur={cur} total={total}），继续等")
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
    for _ in range(24):
        cur, total = read_progress()
        if cur is not None and total:
            log(f"  视频已开始：{cur}s/{total}s")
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

def process_chapter(num, done_set):
    """处理一个章节：把里面所有未完成任务点做完"""
    failed = {}
    scroll_tries = 0

    for _round in range(60):
        nodes = adb.ui_nodes()
        if not nodes:
            time.sleep(1.5)
            continue

        undone = find_undone(nodes)
        if not undone:
            if scroll_tries < 3:
                scroll_tries += 1
                log("  当前屏看不到未完成任务点，向下找...")
                scroll_list()
                continue
            log("  ✅ 本章任务点全部完成")
            return True

        scroll_tries = 0
        label = undone[0]
        kind, target = classify_task(nodes, label)
        key = (kind, label["cy"] // 30)

        if kind == "skip":
            log("  ⏭ 测验/作业类任务点，按要求不做题，跳过")
            failed[key] = 99
            continue
        if kind == "unknown":
            log("  ⚠ 认不出任务点类型，跳过")
            failed[key] = failed.get(key, 0) + 1
            if failed[key] >= 2:
                return False
            time.sleep(1)
            continue

        attempt = failed.get(key, 0)
        if attempt >= 3:
            log("  ⚠ 该任务点多次处理无效，跳过")
            continue

        if kind == "video":
            log(f"  ▶ 处理视频任务点（第 {attempt + 1} 次尝试）")
            speed = config.TARGET_SPEED if attempt == 0 else config.FALLBACK_SPEED
            play_video(target, speed)
            time.sleep(2.5)
            after = adb.ui_nodes()
            still = [n for n in find_undone(after) if abs(n["cy"] - label["cy"]) < 220]
            if still and attempt == 0:
                log(f"  ⚠ {speed} 播完仍显示未完成，改用 {config.FALLBACK_SPEED} 重播")
                failed[key] = 1
            elif still:
                log("  ⚠ 原速重播后仍未完成，跳过")
                failed[key] = 3
            else:
                log("  ✅ 任务点已完成")
                failed.pop(key, None)
        elif kind == "doc":
            open_doc(target)
            after = adb.ui_nodes()
            still = [n for n in find_undone(after) if abs(n["cy"] - label["cy"]) < 220]
            if still:
                log("  ⚠ 课件看完仍显示未完成，跳过")
                failed[key] = 3
            else:
                log("  ✅ 课件任务点已完成")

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

    done = load_progress()
    if done:
        log(f"已加载历史进度 {len(done)} 节: {sorted(done)}")

    chapter_count = 0
    idle_rounds = 0

    try:
        while True:
            nodes = adb.ui_nodes()
            if not is_list_page(nodes):
                log("当前不在章节列表页，正在返回...")
                if not back_to_list():
                    log("⚠ 无法回到列表页，请手动切到章节列表")
                    time.sleep(6)
                continue

            img = adb.screenshot_to_cv()
            secs = scan_sections(img, nodes)
            orange = [s for s in secs if s["color"] == "orange"]
            green = [s for s in secs if s["color"] == "green"]
            log(f"本屏章节 {len(secs)} 个：橙 {len(orange)} 绿 {len(green)}")

            target = pick_target(secs, done)
            if not target:
                idle_rounds += 1
                if idle_rounds > 8:
                    log("🎉 连滚 8 屏都没有橙点章节，应该全部刷完了")
                    break
                log("本屏没有待做章节，向下滚动...")
                scroll_list()
                continue

            idle_rounds = 0
            log(f"➡ 进入章节 {target['num']}（橙点）")
            adb.tap(target["cx"], target["cy"])
            time.sleep(3.5)

            ok = process_chapter(target["num"], done)
            back_to_list()

            done.add(target["num"])
            save_progress(done)
            if ok:
                chapter_count += 1
                log(f"🎉 第 {chapter_count} 节完成（{target['num']}），累计 {len(done)} 节")
            else:
                log(f"⚠ {target['num']} 未完全做完，先记下避免卡死")
            time.sleep(2)

    except KeyboardInterrupt:
        log("\n⚠ 用户中断")
        save_progress(done)
        log(f"本次完成 {chapter_count} 节，累计 {len(done)} 节")
        sys.exit(0)


if __name__ == "__main__":
    main()
