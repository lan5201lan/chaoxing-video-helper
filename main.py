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
    """
    章节排序键。
    - 数字编号：1.2 → (0, 1, 2)，按数字比（1.10 排在 1.9 后面）
    - 无编号章节（如「导论」）→ (-1,)，排最前面
    """
    if re.fullmatch(r"\d+(?:\.\d+)*", num or ""):
        return (0,) + tuple(int(x) for x in num.split("."))
    return (-1,)


# ---------------------------------------------------------------
# 章节列表
# ---------------------------------------------------------------

def section_rows(nodes):
    """
    从控件树抽出当前屏可见的章节行，兼容学习通两种章节列表布局：

    A 旧版：章节号是独立文本节点，如 text="1.1"（形势与政策1 等课程）
    B 新版（2026-12 实测，大学生国家安全教育）：
        每行是一个 ViewGroup，里面有
          - tv_icon ：橙/绿圆圈（圈里印着该章节任务点数，如 "2"）
          - tv_title：章节标题，章节号和标题粘在一起，如 "1.1 总体国家安全观的创立"
        没有编号的章节（如「导论」）tv_title 只有标题本身，靠 resource-id 认出来
    返回 [{num, title, cx, cy}]，num 是进度记录的键；按屏幕 y 从上到下排序。
    """
    rows = []
    _w, _h = adb.last_screen_size() or (1080, 2400)
    top_bar_y = _h * 0.105          # 顶部标题栏（原 250 / 2400）
    label_tab_y = _h * 0.26         # 标签式详情页标签栏所在高度（原 600 / 2400）
    sub_cy = [n["cy"] for n in nodes if (n.get("res_id") or "").endswith("tv_sub_index")]
    for n in nodes:
        t = n["text"]
        if n["y0"] < top_bar_y:                              # 标题栏（课程名也用 tv_title id）
            continue
        if re.fullmatch(config.SECTION_NUM_RE, t):          # A 旧版 / C 的 tv_sub_index 编号
            rows.append({"num": t, "title": t, "cx": n["cx"], "cy": n["cy"]})
            continue
        if not (n.get("res_id") or "").endswith("tv_title"): # B 新版
            continue
        if n["y0"] < label_tab_y and re.match(r"^\d+\s+\S", t):
            # 标签式详情页顶部的「1 学习目标」「2 教学视频」也用 tv_title id，
            # 别把它们当成无编号章节
            continue
        if any(abs(n["cy"] - y) <= 25 for y in sub_cy):
            # C 布局（线性代数等）：编号在 tv_sub_index、纯标题在 tv_title，同一行已经记过编号行
            continue
        m = re.match(r"^(\d+(?:\.\d+)+)\s*(\S.*)$", t)
        if m:
            rows.append({"num": m.group(1), "title": t, "cx": n["cx"], "cy": n["cy"]})
        elif t:
            rows.append({"num": t, "title": t, "cx": n["cx"], "cy": n["cy"]})

    seen, out = set(), []
    bucket = max(1, int(_h / 40))       # 原来 60（2400 屏），按屏高缩放
    for r in sorted(rows, key=lambda r: r["cy"]):
        k = (r["num"], r["cy"] // bucket)
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def _dot_cy(nodes, row):
    """
    取样用的 y。新版布局里标题折成两行时，标题中心会偏离左侧圆圈一截，
    所以优先用同一行 tv_icon（圆圈本身）的中心来采样。
    """
    ic = _dot_icon(nodes, row)
    return ic["cy"] if ic else row["cy"]


def _dot_icon(nodes, row):
    """同一行左侧最近的 tv_icon 控件（圆圈），没有就返回 None"""
    _w, _h = adb.last_screen_size() or (1080, 2400)
    tol = max(40, int(_h * 0.035))          # 2400 屏 ≈84px
    best = None
    for n in nodes:
        if not (n.get("res_id") or "").endswith("tv_icon"):
            continue
        if n["x0"] < row["cx"] and abs(n["cy"] - row["cy"]) <= tol:
            if best is None or abs(n["cy"] - row["cy"]) < abs(best["cy"] - row["cy"]):
                best = n
    return best


def is_list_page(nodes):
    """
    判定是否在课程的「章节」列表页。
    光看章节编号不保险：学习通首页的推荐卡片里有「1.73」「1.81」
    这类评分/人数，同样能被 SECTION_NUM_RE 匹配到，会把首页当成章节页，
    接着按那些坐标去点击就是瞎点（实测过）。
    所以再加一道：课程页有「任务 / 知识图谱 / 章节」标签栏。
    """
    if is_tab_detail_page(nodes):          # 章节详情页的标签栏不是章节列表
        return False
    cnt = len(section_rows(nodes))
    if cnt < 2:
        return False
    if any(n["text"] in ("章节", "任务", "知识图谱") for n in nodes):
        return True
    # 少数版本没有这排标签，这时要求章节数量明显多于首页的偶发数字
    return cnt >= 4


def scan_sections(img, nodes):
    """扫描当前屏可见的章节，附带圆点颜色"""
    secs = []
    for r in section_rows(nodes):
        ic = _dot_icon(nodes, r)
        box = (ic["x0"], ic["y0"], ic["x1"], ic["y1"]) if ic else None
        color = adb.sample_dot_color(img, _dot_cy(nodes, r), box=box, row_cx=r["cx"])
        secs.append({"num": r["num"], "title": r["title"],
                     "cx": r["cx"], "cy": r["cy"], "color": color})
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
    diag_saved = False
    for _ in range(max_scroll):
        nodes = adb.ui_nodes()
        if not is_list_page(nodes):
            return None
        img = adb.screenshot_to_cv()
        secs = scan_sections(img, nodes)
        orange = [s for s in secs if s["color"] == "orange"]
        green = [s for s in secs if s["color"] == "green"]
        log(f"本屏章节 {len(secs)} 个：橙 {len(orange)} 绿 {len(green)}")
        if secs:
            log("   " + "  ".join(f"{s['num']}={s['color']}" for s in secs))
        if not orange and not green and not diag_saved:
            # 整屏一个橙点/绿点都没认出来：多半是圆点颜色没采到（分辨率/布局差异）
            diag_saved = True
            icons = sum(1 for n in nodes if (n.get("res_id") or "").endswith("tv_icon"))
            note = f"圆点控件 {icons} 个"
            if img is not None:
                ih, iw = img.shape[:2]
                if nodes and (max(n["x1"] for n in nodes) > iw * 1.05 or
                              max(n["y1"] for n in nodes) > ih * 1.05):
                    note += f"，但控件坐标({max(n['x1'] for n in nodes)}x{max(n['y1'] for n in nodes)})"
                    note += f" 与截图({iw}x{ih})不匹配"
            try:
                p = os.path.join(config.SCREENSHOT_DIR, "diag_no_color.png")
                cv2.imwrite(p, img)
                log(f"   ⚠ 这一屏没认出橙点/绿点（{note}），截图存到：{p}")
            except Exception:
                pass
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
        rows = section_rows(nodes)
        if not rows:
            return False
        first = min((r["num"] for r in rows), key=sec_key)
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


def looks_logged_out(nodes):
    """
    学习通被顶下线/退到登录页时识别出来，给一句人话提示，
    否则脚本只会反复「当前不在章节列表页，正在返回…」还乱按返回键。
    实测两种形态：
      - 弹窗「你的学习通账号于14:33在【iPhone 15 Pro】设备上登录。…」
      - 登录页含「登录」「密码」「其他登录方式」
    """
    texts = [n["text"] for n in nodes if n["text"]]
    if any("学习通账号于" in t for t in texts):
        return "被顶下线弹窗"
    if "其他登录方式" in texts or ("密码" in texts and "登录" in texts):
        return "登录页"
    return None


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

def _node_words(n):
    """节点的文字+描述（小写），兼容把按钮文字写在 content-desc 的控件"""
    return ((n.get("text") or "") + " " + (n.get("desc") or "")).lower()


def _task_area(nodes, label):
    """取「任务点」标签下方、下一个任务点标签之前的那块区域里的节点"""
    below = [n for n in nodes if n["y0"] > label["y1"]]
    below.sort(key=lambda n: n["y0"])
    _w, _h = adb.last_screen_size() or (1080, 2400)
    limit_y = label["y1"] + int(_h * 0.625)      # 原 1500px / 2400 屏
    for n in below:
        if n["cls"] == "TextView" and n["text"] in (
                config.TASK_LABEL_UNDONE, config.TASK_LABEL_DONE):
            if n["y0"] < limit_y:
                limit_y = n["y0"]
            break
    return [n for n in below if n["y0"] < limit_y]


def classify_task(nodes, label):
    """
    判断某个未完成任务点（label）下面是什么类型
    返回 ('video'|'doc'|'skip'|'unknown', 目标节点)
    """
    _w, _h = adb.last_screen_size() or (1080, 2400)
    area = _task_area(nodes, label)

    # 1) 只要文字/描述里写着「播放」就当播放按钮——新版学习通里播放三角
    #    可能是 ImageView / View 甚至 content-desc="播放"，不再一定是 Button；
    #    以前只认 Button 会一直「认不出播放按钮」。
    for n in area:
        if "播放" in _node_words(n):
            return "video", n
    # 2) 写着「视频」的可点节点 / 视频容器
    for n in area:
        if "视频" in _node_words(n) and (
                n.get("clickable") or n.get("cls") in ("VideoView", "SurfaceView")):
            return "video", n
    for n in area:
        t = (n["text"] or "").lower()
        if t and t.endswith(tuple(e.lower() for e in config.DOC_EXTS)):
            return "doc", n
    for n in area:
        if any(k in (n["text"] or "") for k in config.SKIP_TASK_KEYWORDS):
            return "skip", n
    # 3) 兜底：标签下方那块最大的可点区域（新 UI 的视频封面卡片，中央白色 ▶）
    cands = []
    for n in area:
        if not n.get("clickable"):
            continue
        nw, nh = n["x1"] - n["x0"], n["y1"] - n["y0"]
        if nw >= _w * 0.30 and nh >= _h * 0.08:
            cands.append(n)
    if cands:
        return "video", max(cands, key=lambda n: (n["x1"] - n["x0"]) * (n["y1"] - n["y0"]))
    return "unknown", None


def _guess_video_btn(img, label, area):
    """
    认不出播放按钮时的最后兜底：
    - 先在任务点区域里 OCR「播放 / 开始 / 点击 / ▶」字样，点它；
    - 再不行就点这块区域的正中（视频封面卡片本身一般就是可点的）。
    返回 ({"cx","cy"}, 说明) 或 (None, 说明)
    """
    w, h = (img.shape[1], img.shape[0]) if img is not None else ((adb.last_screen_size() or (1080, 2400))[::-1])
    y0 = max(0, label["y1"] + 4)
    if area:
        y1 = max(n["y1"] for n in area)
    else:
        y1 = min(h, label["y1"] + int(h * 0.45))
    y0r, y1r = y0 / h, min(1.0, (y1 + int(h * 0.02)) / h)
    if img is not None and y1r > y0r:
        for rect in ((0.0, 1.0, y0r, y1r),):
            for enhance in (False, True):
                try:
                    items = _ocr_region(img, rect, scale=2, enhance=enhance)
                except Exception:
                    items = []
                for t, cx, cy in items:
                    tt = t.replace("▶", "▶").replace("►", "▶").strip()
                    if any(k in tt for k in ("播放", "开始", "点击", "▶")):
                        return {"cx": int(cx), "cy": int(cy)}, f"OCR 看到「{tt}」"
    if y1 - y0 >= 40:
        cy = int(y0 + (y1 - y0) * 0.55)
        return {"cx": int(w * 0.5), "cy": cy}, f"按视频封面区域居中点击 ({int(w*0.5)},{cy})"
    return None, "任务点下方没找到可点的视频区域"


def _dump_task_area(nodes, label, area):
    """认不出时把这块区域的控件打印出来，方便排查（也方便反馈给我看结构）"""
    log(f"   区域控件 {len(area)} 个：")
    for n in area[:10]:
        t = (n.get("text") or "")[:16]
        d = (n.get("desc") or "")[:12]
        log(f"     {n['cls']:<14} y={n['y0']}~{n['y1']} click={int(bool(n.get('clickable')))} "
            f"text={t!r} desc={d!r}")


def find_undone(nodes):
    """找出所有「未完成」任务点的标签节点"""
    return [n for n in nodes
            if n["cls"] == "TextView" and n["text"] == config.TASK_LABEL_UNDONE]


# ---------------------------------------------------------------
# 播放器：倍速 + 等待播完
# ---------------------------------------------------------------

def _looks_like_clock(text):
    """文字里是否含 mm:ss / hh:mm:ss 形式的时间"""
    return bool(re.search(r"\d{1,2}:\d{2}(?::\d{2})?", text or ""))


def _controls_shown_ocr(img):
    """
    判断播放器控件是否已显示：底部时间/总时长能 OCR 出来才算。
    （旧实现用整条底部 scale=1.5 找时间文字，字太小会认不出，误报未显示）
    """
    if img is None:
        return False
    try:
        cur, total = _ocr_progress(img)
    except Exception:
        return False
    return cur is not None or total is not None


def controls_visible(img):
    return _controls_shown_ocr(img)


def wake_controls(max_try=4):
    """点画面把控件唤出来，直到 OCR 真的看到时间/倍速文字"""
    for _ in range(max_try):
        if _controls_shown_ocr(adb.screenshot_to_cv()):
            return True
        adb.tap_ratio(0.5, 0.35)
        time.sleep(1.0)
    return _controls_shown_ocr(adb.screenshot_to_cv())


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


def _is_169(img):
    """横屏画面是不是 16:9 及更方的比例（雷电等模拟器）；20:9 手机会返回 False"""
    if img is None:
        return False
    h, w = img.shape[:2]
    return w > h and (w / float(h)) < 1.9


def _speed_btn_pos(img):
    if _is_169(img):
        return getattr(config, "PLAYER_SPEED_BTN_RATIO_169", config.PLAYER_SPEED_BTN_RATIO)
    return config.PLAYER_SPEED_BTN_RATIO


def _speed_menu_pos(name, img):
    if _is_169(img):
        m = getattr(config, "SPEED_MENU_RATIO_169", None)
        if m and name in m:
            return m[name]
    return config.SPEED_MENU_RATIO[name]


def set_speed(name):
    """
    切换倍速。
    实测两个坑：
      1. 必须先点一下画面让控件「激活」，直接点右下角倍速是没反应的；
      2. 换新视频时播放器布局可能和上一节不同，固定坐标会点空 —— 所以改成
         先用 OCR 找到"倍速"两个字再点，菜单出来后也按文字点选项。
    另外：模拟器里 OCR 常认不出菜单文字，只要确认菜单弹出来了（OCR 认到
    ≥2 项，或右侧区域画面明显变化），就直接按档位的固定比例坐标点，不再
    因为 OCR 读不出来而放弃倍速。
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
            adb.tap_ratio(*_speed_btn_pos(img))
        time.sleep(1.5)

        shot = adb.screenshot_to_cv()
        menu = read_speed_menu(shot)
        if len(menu) >= 2:
            if name in menu:
                adb.tap(int(menu[name][0]), int(menu[name][1]))
                log(f"  已选倍速：{name}（菜单文字定位）")
            else:
                adb.tap_ratio(*_speed_menu_pos(name, shot))
                log(f"  已选倍速：{name}（按档位固定位置，OCR 认到 {len(menu)} 项）")
            time.sleep(1.3)
            return True
        if _speed_locked_toast(shot):
            # 实测（大学生国家安全教育）：点倍速弹 toast
            # 「该视频教师已关闭倍速功能，任务点完成后可倍速」，不是没点中
            log("  ℹ 该视频被教师关闭了倍速（任务点完成后才能倍速），按原速播放")
            return "locked"

        # OCR 一项都没认出（模拟器里很常见）：不能再干等重试，
        # 直接按档位固定比例位置点一下，能不能生效由 apply_speed 实测倍速验证。
        adb.tap_ratio(*_speed_menu_pos(name, shot))
        log(f"  菜单文字没识别到，按固定位置点了 {name}（稍后按实测倍速确认）")
        time.sleep(1.3)
        return True


SPEED_LOCKED_REGION = (0.05, 0.95, 0.28, 0.72)


def _speed_locked_toast(img):
    """识别「教师已关闭倍速」的 toast（屏幕中间一条）"""
    if img is None:
        return False
    for text, _cx, _cy in _ocr_region(img, SPEED_LOCKED_REGION):
        if "关闭倍速" in text or "教师已关闭" in text:
            return True
    return False


# 播放器时间文字位置（相对横屏宽高）。实测要点：
#  1. 上下必须留出留白，裁得太贴边 OCR 直接识别失败
#  2. 右下角总时长和"倍速"按钮是上下叠着放的，所以纵向范围要卡在按钮之上
TIME_LEFT_REGION = (0.015, 0.150, 0.770, 0.930)    # 左下：当前播放时间（兼容 16:9/20:9）
TIME_RIGHT_REGION = (0.860, 0.995, 0.770, 0.930)   # 右下：视频总时长
SPEED_BTN_REGION = (0.900, 1.000, 0.900, 0.995)    # 右下角"倍速"按钮
SPEED_MENU_REGION = (0.760, 1.000, 0.020, 1.000)   # 点开后弹出的竖排倍速菜单


def _ocr_region(img, rect, scale=2, enhance=False):
    """
    在指定区域做 OCR，返回 [(文本, 屏幕cx, 屏幕cy)]。
    enhance=True：转灰度 + CLAHE 增强对比（白底 PPT 视频上的白色小时间文字
    直接 OCR 经常认不出）。四周留 16px 边，避免文字贴边被裁掉。
    """
    h, w = img.shape[:2]
    x0, x1, y0, y1 = rect
    ox, oy = int(w * x0), int(h * y0)
    crop = img[oy:int(h * y1), ox:int(w * x1)]
    if crop.size == 0:
        return []
    big = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    if enhance:
        gray = cv2.cvtColor(big, cv2.COLOR_BGR2GRAY)
        clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
        big = cv2.cvtColor(clahe.apply(gray), cv2.COLOR_GRAY2BGR)
    pad = 16
    big2 = cv2.copyMakeBorder(big, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
    return [(t, ox + (cx - pad) / scale, oy + (cy - pad) / scale)
            for t, _c, cx, cy in adb.ocr_image(big2)]


def _clock_lines(items, tol=24):
    """把同一水平行的 OCR 片段聚在一起，每行保留 [(文本, cx), ...]"""
    lines = []
    for text, cx, cy in sorted(items, key=lambda t: (t[2], t[1])):
        for ln in lines:
            if abs(ln["cy"] - cy) <= tol:
                ln["parts"].append((text, cx))
                break
        else:
            lines.append({"cy": cy, "parts": [(text, cx)]})
    return lines


def _parse_clock_parts(parts):
    """
    同一行的若干 OCR 片段 → 秒数；没有时间返回 None。
    实测坑：左下时间「29:41」旁边紧挨着平台图标文字「im」，旧逻辑把整行
    拼成「29:41im」再当整体解析，永远解析失败 → 一直读不到当前时间。
    所以先逐段单独解析，整行拼接/取子串只作为拆分数字（如 '57:' + '11'）的兜底。
    """
    parts = sorted(parts, key=lambda p: p[1])
    for text, _cx in parts:
        r = adb.read_clock([text])
        if r:
            return r[0][0]
    if len(parts) > 1:
        joined = "".join(t for t, _cx in parts)
        r = adb.read_clock([joined])
        if r:
            return r[0][0]
        # 拼接里混了别的字（'29:41' + 'im'）：从原始串里直接抠形如时间的一段
        m = re.search(r"(?<!\d)(\d{1,2}:\d{2}(?::\d{2})?)(?!\d)", joined.upper())
        if m:
            r = adb.read_clock([m.group(1)])
            if r:
                return r[0][0]
        # 相邻两三个片段拼起来试（时间被拆碎、中间夹了别的片段）
        for k in range(len(parts) - 1):
            for span in (2, 3):
                if k + span <= len(parts):
                    cand = "".join(t for t, _ in parts[k:k + span])
                    r = adb.read_clock([cand])
                    if r:
                        return r[0][0]
    return None


def _clocks_in_text(text):
    """从一段 OCR 文字里抠出所有时间子串 → [秒]。兼容 '29:41im'、'1:0S:48'"""
    t = (text or "").upper().replace("：", ":")
    out = []
    for m in re.finditer(r"(?<!\d)(\d{1,3}:\d{2}(?::\d{2})?)(?![\d:])", t):
        for sec, _raw in adb.read_clock([m.group(1)]):
            if sec <= 8 * 3600:
                out.append(sec)
    if not out:
        # 数字被 OCR 认错（O/0、S/5、B/8…）时整体兜底纠错
        for sec, _raw in adb.read_clock([t]):
            if sec <= 8 * 3600:
                out.append(sec)
    return out


def _all_clocks(img, rect, scale=2, enhance=False):
    """OCR 区域里所有时间 → [(秒, cx, cy)]；同一行多个时间 / 拆碎的数字都能拼出来"""
    items = _ocr_region(img, rect, scale=scale, enhance=enhance)
    if not items:
        return []
    out = []
    for ln in _clock_lines(items, 30):
        parts = sorted(ln["parts"], key=lambda p: p[1])
        for text, cx in parts:
            for sec in _clocks_in_text(text):
                out.append((sec, cx, ln["cy"]))
        if len(parts) > 1:
            for sec in _clocks_in_text("".join(t for t, _ in parts)):
                out.append((sec, parts[0][1], ln["cy"]))
            for k in range(len(parts) - 1):
                for span in (2, 3):
                    if k + span <= len(parts):
                        cand = "".join(t for t, _ in parts[k:k + span])
                        for sec, _raw in adb.read_clock([cand]):
                            out.append((sec, parts[k][1], ln["cy"]))
    seen, uniq = set(), []
    for sec, cx, cy in out:
        key = (sec, int(round(cx / 14)), int(round(cy / 24)))
        if key not in seen:
            seen.add(key)
            uniq.append((sec, cx, cy))
    return uniq


def _read_clock_region(img, rect, scale=2):
    """在指定区域里读一个时间值。普通 OCR 读不到时换增强图（白底白字/小字）再读"""
    for enh, sc in ((False, scale), (True, max(scale, 3))):
        items = _ocr_region(img, rect, scale=sc, enhance=enh)
        if not items:
            continue
        for ln in _clock_lines(items, 24):
            sec = _parse_clock_parts(ln["parts"])
            if sec is None:
                got = _clocks_in_text("".join(t for t, _ in ln["parts"]))
                sec = got[0] if got else None
            if sec is not None:
                return sec
    return None


def _read_clocks_region(img, rect, scale=2):
    """OCR 指定区域里所有时间 → [(秒, cx, cy)]"""
    return _all_clocks(img, rect, scale=scale)


def _progress_from_nodes():
    """兜底：从控件树（uiautomator）里找播放器时间文字"""
    try:
        nodes = adb.ui_nodes()
    except Exception:
        return None, None
    clocks = []
    for n in nodes:
        for txt in (n.get("text"), n.get("desc")):
            for sec, _raw in adb.read_clock([txt]):
                if sec <= 8 * 3600:
                    clocks.append((sec, n["cx"], n["cy"]))
    if not clocks:
        return None, None
    clocks.sort(key=lambda c: c[1])
    cur = clocks[0][0]
    total = max(c[0] for c in clocks[1:]) if len(clocks) > 1 else None
    if total is not None and total < cur:
        total = None
    return cur, total


TIME_RIGHT_WIDE = (0.780, 1.000, 0.700, 1.000)   # 右下大块（总时长位置各播放器略有差异）
PLAYER_BOTTOM_BAND = (0.0, 1.000, 0.700, 1.000)   # 整条底部控件带（当前时间~进度~总时长~倍速）
_FULL_FRAME_TRIED = False     # 全屏 OCR 找总时长：整轮运行只试一次，避免一直慢
_NODE_TOTAL_TRIED = False     # 从控件树补总时长：整轮运行只试一次


def _ocr_progress(img):
    """
    读 (当前时间, 总时长)。左边是当前、右边是总，各自独立读。
    总时长读不到时依次尝试：标准区域 → 右下大区域（普通 / 增强对比 × 2x/3x）
    → 整条底部控件带；候选不要求一定在屏幕最右侧，取「最大且 >= 当前时间」的值。
    （另一台雷电上时间可读但总时长读不到：不同课程画面右下是白底 PPT 白字，
      小区域 OCR 认不出，或者总时长位置/字体尺寸和标定不一样）
    """
    cur = _read_clock_region(img, TIME_LEFT_REGION)
    total = _read_clock_region(img, TIME_RIGHT_REGION)
    max_sec = 8 * 3600

    if total is None:
        for scale, enh in ((2, False), (3, False), (2, True), (3, True)):
            clk = _all_clocks(img, TIME_RIGHT_WIDE, scale=scale, enhance=enh)
            vals = [sc for sc, cx, cy in clk
                    if sc <= max_sec and (cur is None or sc >= cur)]
            if vals:
                total = max(vals)
                break

    if cur is None or total is None:
        clocks = []
        for scale, enh in ((3, False), (2, True), (2, False), (3, True)):
            clocks = _all_clocks(img, PLAYER_BOTTOM_BAND, scale=scale, enhance=enh)
            if clocks:
                break
        w = img.shape[1]
        if cur is None:
            left = [sc for sc, cx, cy in clocks if cx < w * 0.45 and sc <= max_sec]
            if left:
                cur = min(left)
        if total is None:
            if cur is not None:
                # 当前时间已知：底部带里必须「严格大于当前时间」才可能是总时长，
                # 否则会把左下角当前时间自己当成总时长（曾出现 1781s/1781s）
                cand = [sc for sc, cx, cy in clocks if sc <= max_sec and sc > cur]
            else:
                cand = [sc for sc, cx, cy in clocks
                        if sc <= max_sec and cx > w * 0.55]
            if cand:
                total = max(cand)
    # 最后兜底：极少数播放器把总时长放在别处（不在底部），对整屏做一次 OCR，
    # 取右半边最大且不小于当前时间的时间；整轮只试一次
    global _FULL_FRAME_TRIED
    if total is None and cur is not None and not _FULL_FRAME_TRIED:
        _FULL_FRAME_TRIED = True
        ww = img.shape[1]
        for sc, cx, cy in _all_clocks(img, (0.0, 1.0, 0.0, 1.0), scale=1):
            if cx > ww * 0.55 and sc <= max_sec and sc > cur:
                if total is None or sc > total:
                    total = sc
    if cur is not None and total is not None and total < cur:
        total = None
    return cur, total


_NOTOTAL_SAVED = False


def _note_missing_total(img):
    """读到当前时间但总时长一直读不到：存一张诊断图并提示一次（每轮运行只提示一次）"""
    global _NOTOTAL_SAVED
    if _NOTOTAL_SAVED:
        return
    _NOTOTAL_SAVED = True
    try:
        p = os.path.join(config.SCREENSHOT_DIR, "diag_nototal.png")
        cv2.imwrite(p, img)
        log(f"  ℹ 读到当前时间但没读到总时长，已存截图：{p}")
    except Exception:
        pass


def read_progress(retry=4):
    """
    读播放器时间。读不到就点一下画面把控件唤出来再读。
    不再靠像素亮线判断控件显隐（亮色画面误判会导致从不点击、永远读不到）：
    每轮 OCR 失败 → 直接点画面 → 0.7s 后立刻再读一次；控件本来显示时最多
    被点隐藏一次，下一轮再点又会显示，因此总能读到。连读控件树和存诊断图兜底。
    """
    global _NODE_TOTAL_TRIED
    tried_nodes = False
    for i in range(retry):
        img = adb.screenshot_to_cv()
        if img is not None:
            cur, total = _ocr_progress(img)
            if cur is not None:
                if total is None and not _NODE_TOTAL_TRIED:
                    _NODE_TOTAL_TRIED = True
                    _cur2, _tot2 = _progress_from_nodes()
                    if _tot2 is not None and _tot2 >= cur:
                        total = _tot2
                if total is None:
                    _note_missing_total(img)
                return cur, total
        if i >= 1 and not tried_nodes:
            tried_nodes = True
            cur, total = _progress_from_nodes()
            if cur is not None:
                log(f"  进度从控件树读到：{cur}s/{total if total else '?'}s")
                return cur, total
        # 没读到 → 点画面唤出控件，随后立刻再截一次（别用 tap_ratio，
        # 它内部又截一次图，磨蹭 1s 多，控件早就自动隐藏了）
        if img is not None:
            hh, ww = img.shape[:2]
            adb.tap(int(ww * 0.5), int(hh * 0.35))
        else:
            adb.tap_ratio(0.5, 0.35)
        time.sleep(0.5)
        img = adb.screenshot_to_cv()
        if img is not None:
            cur, total = _ocr_progress(img)
            if cur is not None:
                if total is None:
                    _note_missing_total(img)
                return cur, total
        time.sleep(0.3)
    if not tried_nodes:
        cur, total = _progress_from_nodes()
        if cur is not None:
            log(f"  进度从控件树读到：{cur}s/{total if total else '?'}s")
            return cur, total
    # 仍然读不到：存张图方便排查（只存不阻断）
    try:
        img = adb.screenshot_to_cv()
        if img is not None:
            p = os.path.join(config.SCREENSHOT_DIR, "diag_progress.png")
            cv2.imwrite(p, img)
    except Exception:
        pass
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


VIDEO_END_MARKERS = ("重播", "重新播放", "再播一次", "再次播放", "播放完成", "已播完", "视频播完")


def _video_end_marker(ocr_items):
    """OCR 里是否出现「重播/重新播放/播放完成」等视频结束标志"""
    for item in ocr_items:
        text = item[0] if isinstance(item, (tuple, list)) else str(item)
        t = (text or "").replace(" ", "")
        if any(k in t for k in VIDEO_END_MARKERS):
            return True
    return False


def wait_video_done(retry_speed=None):
    """
    等视频播完，返回 True 表示正常结束。
    retry_speed 非空时在第一次读到当前时间后补设一次倍速（总时长读不到时也照试）。
    总时长一直读不到时也能结束：检测「重播/重新播放」等播放结束标志；
    播放器自动退出；或当前时间连续 3 次不前进。
    """
    start = time.time()
    log("  等待视频播放完成...")
    last_cur, stall = None, 0
    speed_retried = retry_speed is None
    while time.time() - start < config.VIDEO_MAX_WAIT:
        # 播放器自己退出了（变回竖屏）也算播完
        w, h = adb.screen_wh()
        if w < h:
            log("  播放器已自动退出，按播完处理")
            return True

        img = adb.screenshot_to_cv()
        if img is not None:
            ocr_items = adb.ocr_image(img)
            if not handle_quiz_and_decide(ocr_items):
                return False
            if _video_end_marker(ocr_items):
                log("  ✅ 检测到播放结束标志（重播/播放完成），按播完处理")
                time.sleep(2)
                return True

        cur, total = read_progress()
        if cur is not None and not speed_retried:
            speed_retried = True
            log(f"  ℹ 已读到进度，重新尝试设置倍速 {retry_speed}...")
            apply_speed(retry_speed)
            cur, total = read_progress()

        if cur is not None and total is not None:
            left = total - cur
            log(f"  进度 {cur}s/{total}s（剩余 {left}s）")
            if left <= config.VIDEO_END_MARGIN:
                log("  ✅ 视频已播到结尾")
                time.sleep(2)
                return True
        elif cur is not None:
            log(f"  进度 {cur}s/未知（总时长没读到；按结束标志/自动退出/进度停住判定播完）")
        else:
            log("  读不到进度，继续等")

        # 兜底：当前时间连续 3 次不前进（总时长读不到时也能收尾），按播完处理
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
        res = set_speed(name)
        if res == "locked":
            return False                 # 老师关了倍速，重试也没用，直接原速播
        time.sleep(1.0)
        before, _total = read_progress()
        if before is None:
            log("  ⚠ 读不到播放时间，暂时无法确认倍速，稍后再试")
            time.sleep(2)
            continue
        t0 = time.time()
        time.sleep(9)
        after, _t2 = read_progress()
        if after is None:
            log("  ⚠ 读不到播放时间，无法确认倍速是否生效")
            continue
        rate = (after - before) / max(1.0, time.time() - t0)
        log(f"  实测倍速 ≈ {rate:.2f}x")
        if name == config.FALLBACK_SPEED:
            return rate <= 1.4
        if rate >= 1.5:
            return True
        log("  ⚠ 倍速没吃上，再来一次")
    log(f"  ⚠ {name} 倍速暂未确认生效（稍后会再试一次）")
    return False


def _expand_portrait_player():
    """
    有的模拟器（实测雷电 1080x1920）里学习通视频先以竖屏小窗播放：
    视频在前半屏，控件横排在上半屏，右侧有个全屏展开按钮。点它才会切成
    横屏全屏播放器。用 OCR 找那一行的总时长文字，再点它右边一点的位置。
    返回 True 表示已尝试点击（是否横屏由调用方复查）。
    """
    adb.tap_ratio(0.5, 0.16)          # 点视频区域唤出控件
    time.sleep(0.9)
    img = adb.screenshot_to_cv()
    if img is None:
        return False
    h, w = img.shape[:2]
    clocks = []
    for text, cx, cy in _ocr_region(img, (0.0, 1.0, 0.05, 0.34), scale=2):
        if adb.read_clock([text]):
            clocks.append((cx, cy, text))
    if clocks:
        clocks.sort(key=lambda c: c[0])
        cx, cy, _t = clocks[-1]       # 最右的时间 = 总时长
        y = cy
        x = min(w - 3, int(cx + w * 0.055))
        log(f"  竖屏播放器：点全屏展开 @({x},{int(y)})")
        adb.tap(x, int(y))
        return True
    # OCR 没认出时间：按实测比例兜底点右下角展开图标
    x, y = int(w * 0.955), int(h * 0.172)
    log(f"  竖屏播放器（未读到时间）：尝试点全屏展开 @({x},{y})")
    adb.tap(x, y)
    return True


def play_video(btn, speed=None):
    """播放一个视频任务点"""
    speed = speed or config.TARGET_SPEED
    adb.tap(btn["cx"], btn["cy"])
    time.sleep(3.5)

    for _ in range(8):
        w, h = adb.screen_wh()
        if w > h:
            break
        time.sleep(1.5)
    if w <= h:
        # 竖屏小窗播放器（模拟器常见）：点全屏展开，等它转成横屏
        _expand_portrait_player()
        for _ in range(10):
            time.sleep(1.5)
            w, h = adb.screen_wh()
            if w > h:
                break
    if w <= h:
        log("  ⚠ 没能进入横屏播放")
        return False

    log("  已进入播放器，等视频真正开始播放...")
    deadline = time.time() + 40
    started, warned = False, False
    while time.time() < deadline:
        cur, total = read_progress(retry=2)
        if cur is not None:
            log(f"  视频已开始：{cur}s/{total if total else '?'}s")
            started = True
            break
        if not warned:
            warned = True
            w0, h0 = adb.screen_wh()
            log(f"  ℹ 还没读到播放时间（画面 {w0}x{h0}），点画面唤出控件后继续重试...")
        time.sleep(1.0)
    if not started:
        log("  ⚠ 40s 内没读到播放时间（可能控件隐藏/画面太亮），先按已开始继续，设置倍速时会再试")

    speed_ok = apply_speed(speed)
    ok = wait_video_done(retry_speed=(None if speed_ok else speed))
    exit_player()
    return ok


def open_doc(node):
    """打开课件停留一会儿再退出（旧版详情页的课件任务点）"""
    adb.tap(node["cx"], node["cy"])
    log(f"  打开课件，停留 {config.DOC_STAY_SECONDS}s")
    time.sleep(config.DOC_LOAD_SECONDS)
    time.sleep(config.DOC_STAY_SECONDS)
    adb.key_back()
    time.sleep(2.5)


# ---------------------------------------------------------------
# 新版「标签式」章节详情页（实测：线性代数(第17期）、大学生国家安全教育）
#
# 页面结构：标题下面是横向可滑的标签栏
#   1 学习目标 | 2 教学视频 | 3 教学课件 | 4 本节测验 | 5 知识拓展
# 每个标签下面是各自的内容：
#   - 教学视频：一个或多个视频任务点，未完成是「任务点」+「播放」按钮，
#               完成是「任务点已完成」；视频多了要往下滑才看得到
#   - 教学课件：一个或多个文件（.ppt/.pdf…）；点开是竖屏文档阅读器，
#               要一路滑到底部
#   - 本节测验/章节测验/本节自测：做题，按规矩一律不碰
# 旧版详情页没有这条标签栏，仍走原来的 process_chapter 逻辑。
# ---------------------------------------------------------------

TAB_PAGE_HINTS = ("学习目标", "教学视频", "教学课件", "本节测验",
                  "本节自测", "章节测验", "知识拓展", "视频")


def detail_tabs(nodes):
    """
    读出详情页标签栏里的标签 [{name, node, clickable}]；不是标签式页返回 []。

    不写死标签栏的像素高度（1080x2400 上是 y≈380~530，模拟器 900x1600 上
    只有 y≈220~300，写死必然认不出来）：改为按文字特征 + 同一水平行聚类。
    标签节点常有内外两层（可点的 LinearLayout + 普通 TextView 同文案），
    同名去重时优先保留 clickable 的外层，点得更准。
    """
    cands = []
    for n in nodes:
        m = re.match(r"^\d+\s*(\S{1,8})$", (n["text"] or "").strip())
        if not m:
            continue
        cands.append((m.group(1), n))
    if len(cands) < 2:
        return []

    # 按中心 y 聚成若干水平行
    groups = []          # [代表cy, 行高, [(name, node)]]
    for name, n in sorted(cands, key=lambda x: x[1]["cy"]):
        placed = False
        for g in groups:
            tol = max(30, g[1] * 0.6)
            if abs(g[0] - n["cy"]) <= tol:
                g[2].append((name, n))
                placed = True
                break
        if not placed:
            groups.append([n["cy"], max(20, n["y1"] - n["y0"]), [(name, n)]])

    best = None
    best_cnt = 0
    for cy, hh, items in groups:
        names = {nm for nm, _ in items}
        if len(names) < 2:
            continue
        if not any(any(k in nm for k in TAB_PAGE_HINTS) for nm in names):
            continue
        xs = [n["cx"] for _, n in items]
        if max(xs) - min(xs) < max(60, hh):      # 竖直排列的序号列表不算标签栏
            continue
        if len(names) > best_cnt:
            best, best_cnt = items, len(names)
    if not best:
        return []

    tabs = {}
    for name, n in best:
        cur = tabs.get(name)
        if cur is None or (n["clickable"] and not cur["clickable"]):
            tabs[name] = {"name": name, "node": n, "clickable": n["clickable"]}
    return list(tabs.values())


def _content_top(nodes):
    """当前标签页内容区的起始 y（标签栏下沿之下）"""
    tabs = detail_tabs(nodes)
    if tabs:
        return max(t["node"]["y1"] for t in tabs) + 5
    _w, h = adb.last_screen_size() or (1080, 2400)
    return int(h * 0.22)


def is_tab_detail_page(nodes):
    tabs = detail_tabs(nodes)
    if len(tabs) < 2:
        return False
    return any(t["name"] in TAB_PAGE_HINTS for t in tabs)


def ensure_tab(keyword):
    """
    切到名字里含 keyword 的标签（如 '学习视频'→用 '视频'、'课件'、'学习目标'）。
    标签栏横向可滚动，当前屏看不到就左右滑着找；已经是当前标签就直接算到位。
    """
    for direction in ("left", "right"):
        for _ in range(5):
            nodes = adb.ui_nodes()
            tabs = detail_tabs(nodes)
            for t in tabs:
                if keyword in t["name"]:
                    nd = t["node"]
                    # 不能靠 clickable 判断「是不是当前标签」：有的模拟器/ROM 里
                    # 选中和未选中的标签都报 clickable=false，之前据此跳过点击，
                    # 结果人还停在「学习目标」页却以为已经切到「教学视频」了。
                    # 统一直接点，点当前标签也无害。
                    log(f"  👉 点击标签：{t['name']} @({nd['cx']},{nd['cy']})")
                    adb.tap(nd["cx"], nd["cy"])
                    time.sleep(3.0)
                    return True
            if tabs:
                log("  当前标签：" + " / ".join(
                    f"{t['name']}{'*' if t['node'].get('selected') else ''}" for t in tabs))
            w, h = adb.screen_wh()
            ys = [t["node"]["cy"] for t in tabs]
            y = int(sum(ys) / len(ys)) if ys else int(h * 0.16)
            if direction == "left":
                adb.swipe(int(w * 0.83), y, int(w * 0.23), y, 350)
            else:
                adb.swipe(int(w * 0.23), y, int(w * 0.83), y, 350)
            time.sleep(0.7)
    return False


def _same_img(a, b):
    if a is None or b is None or a.shape != b.shape:
        return False
    return float(cv2.absdiff(a, b).mean()) / 255.0 < 0.003


def _scroll_tab_top(max_swipes=5):
    """把当前标签的内容区滑回顶部"""
    w, h = adb.screen_wh()
    prev = adb.screenshot_to_cv()
    for _ in range(max_swipes):
        adb.swipe(int(w * 0.5), int(h * 0.375), int(w * 0.5), int(h * 0.77), 350)
        time.sleep(0.9)
        img = adb.screenshot_to_cv()
        if _same_img(prev, img):
            return
        prev = img


def _scroll_tab_down():
    """当前标签内容区向下翻一屏"""
    w, h = adb.screen_wh()
    adb.swipe(int(w * 0.5), int(h * 0.77), int(w * 0.5), int(h * 0.31), 400)
    time.sleep(1.2)


def _block_fp(img, label, size=16):
    """
    任务点块的画面指纹（标签下面那块视频封面缩略图的灰度小图）。
    用来识别「这一块已经播过了」，防止页面状态没及时刷新时把同一条视频重播。
    """
    if img is None:
        return None
    h = img.shape[0]
    y0 = min(h - 1, label["y1"] + 40)
    y1 = min(h, y0 + int(h * 0.133))         # 原 320px / 2400 屏
    if y1 - y0 < 20:
        return None
    patch = cv2.cvtColor(img[y0:y1, :], cv2.COLOR_BGR2GRAY)
    return cv2.resize(patch, (size, size), interpolation=cv2.INTER_AREA).astype("float32")


def _fp_match(a, b, thr=14.0):
    if a is None or b is None:
        return False
    return float(cv2.absdiff(a, b).mean()) <= thr


def watch_tab_videos():
    """处理「教学视频」标签：把所有未完成视频逐个播完，视频多了会往下滑着找"""
    _scroll_tab_top()
    tried = []            # 已经处理过的视频块指纹
    img = adb.screenshot_to_cv()
    still = 0
    said = False
    for _ in range(30):
        nodes = adb.ui_nodes()
        img = adb.screenshot_to_cv()
        top = _content_top(nodes)
        undone = [n for n in nodes
                  if (n["text"] == config.TASK_LABEL_UNDONE or
                      ("任务点" in n["text"] and "已完成" not in n["text"]))
                  and n["y0"] > top]
        done_cnt = sum(1 for n in nodes
                       if n["text"] == config.TASK_LABEL_DONE and n["y0"] > top)
        if not said:
            said = True
            log(f"  ℹ 教学视频页：未完成任务点 {len(undone)} 个，已完成 {done_cnt} 个")
            if not undone and not done_cnt:
                # 一个任务点都没读到：把当前页面存图+存控件文字，方便排查
                # （多半是标签没切过去，或模拟器里这块内容是 WebView 读不到控件）
                try:
                    cv2.imwrite(os.path.join(config.SCREENSHOT_DIR,
                                             "diag_video_tab.png"), img)
                except Exception:
                    pass
                texts = []
                for n in nodes:
                    if n["y0"] > top and n["text"] and n["text"] not in texts:
                        texts.append(n["text"])
                log("  ⚠ 视频页没读到任何任务点，当前页文字：" +
                    " | ".join(texts[:12]))
                log("     截图已存到 screenshots\\diag_video_tab.png")
        target = None
        for n in sorted(undone, key=lambda x: x["y0"]):
            fp = _block_fp(img, n)
            if any(_fp_match(fp, t) for t in tried):
                continue
            target = (n, fp)
            break
        if target is not None:
            label, fp = target
            kind, btn = classify_task(nodes, label)
            tried.append(fp)
            if kind == "video" and btn is not None:
                log("  ▶ 教学视频任务点：开始播放")
                ok = play_video(btn, config.TARGET_SPEED)
                log("  ✅ 视频播完，继续找下一个" if ok else "  ⚠ 视频没播成，跳过这个")
            elif kind == "skip":
                log("  ⏭ 测验类任务点，跳过")
            else:
                # 新版界面播放三角可能只是视频封面上的图标（控件树里没有「播放」二字）。
                # 先 OCR 找「播放/开始」文字，再不行直接点视频封面中心。
                area = _task_area(nodes, label)
                guess, note = _guess_video_btn(img, label, area)
                if guess is not None:
                    log(f"  ℹ 没找到写着「播放」的按钮（{note}），改按视频封面直接点播")
                    ok = play_video(guess, config.TARGET_SPEED)
                    log("  ✅ 视频播完，继续找下一个" if ok else "  ⚠ 视频没播成，跳过这个")
                else:
                    log(f"  ⚠ 认不出这个任务点的播放按钮（{note}），跳过")
                    _dump_task_area(nodes, label, area)
                    try:
                        cv2.imwrite(os.path.join(config.SCREENSHOT_DIR,
                                                 "diag_unknown_play.png"), img)
                        log("     截图已存到 screenshots\\diag_unknown_play.png")
                    except Exception:
                        pass
            time.sleep(1.5)
            still = 0
            continue
        # 当前屏没有新的未完成任务点：往下滑看是不是还有第二个/第三个视频
        _scroll_tab_down()
        img2 = adb.screenshot_to_cv()
        if _same_img(img, img2):
            still += 1
            if still >= 2:
                break                       # 滑不动了 = 到底了
        else:
            still = 0
    log("  ✅ 教学视频标签处理完")


def _is_doc_name(text):
    """.ppt/.pdf/.docx 等可打开阅读的课件；.swf 打开是系统分享面板，不算"""
    t = (text or "").strip().lower()
    if t.endswith(".swf"):
        return False
    return any(t.endswith(e) for e in config.DOC_EXTS)


def scroll_doc_to_bottom(max_swipes=80):
    """把文档阅读器里的课件一路滑到最底部"""
    prev = adb.screenshot_to_cv()
    same = 0
    for i in range(max_swipes):
        w, h = adb.screen_wh()
        adb.swipe(int(w * 0.5), int(h * 0.79), int(w * 0.5), int(h * 0.29), 350)
        time.sleep(0.9)
        img = adb.screenshot_to_cv()
        if _same_img(prev, img):
            same += 1
            if same >= 2:
                log(f"  课件已滑到底部（滑动 {i + 1} 次）")
                break
        else:
            same = 0
        prev = img
    else:
        log("  ⚠ 课件滑动次数用尽")
    time.sleep(1.5)


def _leave_doc_viewer():
    """退出文档阅读器回到章节详情页"""
    for _ in range(4):
        nodes = adb.ui_nodes()
        if is_tab_detail_page(nodes):
            return True
        hit = None
        for n in nodes:
            if n["clickable"] and (n["text"] == "返回按钮" or
                                   (n.get("res_id") or "").endswith("web_toolbar_left_action")):
                hit = n
                break
        if hit is not None:
            adb.tap(hit["cx"], hit["cy"])
        else:
            adb.key_back()
        time.sleep(3.0)
    return is_tab_detail_page(adb.ui_nodes())


def watch_tab_courseware():
    """处理「教学课件」标签：逐个打开可阅读课件，滑到底部，退出；.swf 等跳过"""
    done = set()
    for _ in range(10):
        nodes = adb.ui_nodes()
        top = _content_top(nodes)
        files = [n for n in nodes
                 if n["cls"] == "TextView" and n["y0"] > top
                 and _is_doc_name(n["text"]) and n["text"] not in done]
        if not files:
            break
        f = sorted(files, key=lambda n: n["y0"])[0]
        done.add(f["text"])
        log(f"  📖 打开课件：{f['text']}")
        adb.tap(f["cx"], f["cy"])
        time.sleep(config.DOC_LOAD_SECONDS + 1.5)
        scroll_doc_to_bottom()
        _leave_doc_viewer()
        time.sleep(2.5)
    log("  ✅ 教学课件标签处理完")


def process_tab_chapter(num, done_set):
    """新版标签式详情页：学习目标 → 教学视频 → 教学课件；测验/自测不碰"""
    log(f"  📑 新版标签式详情页（章节 {num}）")
    _tabs = detail_tabs(adb.ui_nodes())
    if _tabs:
        log("  识别到标签：" + " / ".join(t["name"] for t in _tabs))
    # 1) 学习目标：点开看一眼
    if ensure_tab("学习目标"):
        log("  👀 学习目标：查看中")
        time.sleep(2.0)

    # 2) 教学视频（有的课程叫「视频」）
    if ensure_tab("视频"):
        log("  🎬 教学视频")
        watch_tab_videos()
    else:
        log("  （没有教学视频标签，跳过）")

    # 3) 教学课件
    if ensure_tab("课件"):
        log("  📄 教学课件")
        watch_tab_courseware()
    else:
        log("  （没有教学课件标签，跳过）")

    # 4) 本节测验 / 本章测验 / 知识拓展：不做题，不碰
    log("  ⏭ 测验类标签按要求跳过")
    return True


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
    first = adb.ui_nodes()
    if is_tab_detail_page(first):
        return process_tab_chapter(num, done_set)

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
    log(f"学习通 自动刷课（只做橙点任务点，绝不做题）  版本 {config.VERSION}")
    log("=" * 54)

    if not adb.adb_ready():
        log("❌ 没有找到可用的 adb（安卓调试工具）")
        log(f"   现在指向的是：{config.ADB_PATH}")
        log("   解决办法（任选一种）：")
        log("   1) 把 adb.exe 放到本文件夹（和 main.py 在一起）")
        log("   2) 在本文件夹新建 adb_path.txt，写一行 adb.exe 的完整路径")
        log("   3) 装过模拟器（MuMu / 雷电 / 夜神）的，adb.exe 就在模拟器目录里")
        log("   4) 或下载 Android platform-tools，把它的目录加进系统 PATH")
        sys.exit(2)

    all_devices = adb.get_devices()
    if not all_devices:
        log("未检测到设备，尝试连接模拟器...")
    ser = adb.auto_connect_emulator()
    if not ser:
        log("❌ 没有可用设备，请先启动模拟器（MuMu / 雷电）或连接手机并开启 USB 调试")
        sys.exit(1)
    if len(all_devices) > 1:
        log(f"ℹ 检测到 {len(all_devices)} 台设备：{', '.join(all_devices)}，已选定 {ser}")
    log(f"✅ 设备: {ser}")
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
    logged_out_warned = False

    chapter_count = 0
    dump_fail = 0

    try:
        while True:
            nodes = adb.ui_nodes()
            if not nodes:
                # 控件树读不到时绝不能当"不在列表页"去按返回，那会把 App 越退越远
                dump_fail += 1
                if dump_fail == 1 or dump_fail % 5 == 0:
                    why = adb.last_adb_error()
                    hint = f"（adb 返回：{why}）" if why else ""
                    log(f"⚠ 读不到界面控件（uiautomator dump 失败），稍等重试...{hint}")
                    if "more than one" in (why or "").lower():
                        # 多设备时重新挑一次并绑定 -s
                        adb.select_device(None)
                        adb.auto_connect_emulator()
                time.sleep(3)
                continue
            dump_fail = 0
            if not is_list_page(nodes):
                why = looks_logged_out(nodes)
                if why:
                    if not logged_out_warned:
                        log(f"⚠ 学习通现在是【{why}】，手机已经不在课程页面里，"
                            f"脚本暂停不动它。请在手机上重新登录/关掉弹窗，"
                            f"回到该课程的「章节」列表页")
                        logged_out_warned = True
                    time.sleep(8)
                    continue
                logged_out_warned = False
                log("当前不在章节列表页，正在返回...")
                if not back_to_list():
                    log("⚠ 无法回到列表页，请手动切到章节列表")
                    time.sleep(6)
                continue
            logged_out_warned = False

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
