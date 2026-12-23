# -*- coding: utf-8 -*-
"""
刷课自动化 - 配置文件
学习通(超星) 视频任务点自动刷课
手机: Android（分辨率脚本自动探测）
"""
import os
import sys

# 脚本版本号（每次修复手动更新，启动时打印在日志第一行，方便确认跑的是不是新版）
VERSION = "2026-12-23-11"


# ADB 可执行文件路径
# 优先用同目录/上级目录下的 adb.exe（便携式分发）；找不到则尝试系统 PATH 里的 adb
def _find_adb():
    # 0. 环境变量优先
    env = os.environ.get("ADB_PATH")
    if env and os.path.exists(env):
        return env
    here = os.path.dirname(os.path.abspath(__file__))
    # 0.1 adb_path.txt（用户手动指定，优先级最高）
    cfg = os.path.join(here, "adb_path.txt")
    if os.path.exists(cfg):
        try:
            with open(cfg, "r", encoding="utf-8") as f:
                p = f.read().strip()
            if p and os.path.exists(p):
                return p
        except Exception:
            pass
    # 1. 脚本同目录
    local = os.path.join(here, "adb.exe")
    if os.path.exists(local):
        return local
    # 1.05 脚本同目录 platform-tools/（压缩包已自带 adb，解压即用）
    for base in (here, os.path.dirname(os.path.abspath(sys.executable)) if getattr(sys, "frozen", False) else here):
        bundled = os.path.join(base, "platform-tools", "adb.exe")
        if os.path.exists(bundled):
            return bundled
    # 2. 上级 tools/platform-tools
    up = os.path.join(os.path.dirname(here), "tools", "platform-tools", "adb.exe")
    if os.path.exists(up):
        return up
    # 3. 打包进 exe 时（PyInstaller），adb 在资源目录
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", here)
        bundled = os.path.join(base, "adb.exe")
        if os.path.exists(bundled):
            return bundled
    # 4. 常见模拟器 / 手机助手自带的 adb
    import glob
    patterns = [
        r"D:\app\MuMuPlayer\nx_main\adb.exe",
        r"D:\app\vivo\pcsuite\adb\adb.exe",
        r"D:\app\vivo\pcsuite\adb_41\adb.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"),
        os.path.expandvars(r"%USERPROFILE%\AppData\Local\Android\Sdk\platform-tools\adb.exe"),
        r"C:\Program Files\Nox\bin\adb.exe",
        r"D:\Program Files\Nox\bin\adb.exe",
        r"C:\Program Files\BlueStacks_nxt\HD-Adb.exe",
    ]
    for p in patterns:
        if os.path.exists(p):
            return p
    for pat in (r"D:\app\*\adb.exe", r"D:\app\*\*\adb.exe",
                r"C:\Program Files\*\adb.exe", r"C:\adb\adb.exe",
                r"C:\platform-tools\adb.exe", r"D:\platform-tools\adb.exe",
                os.path.expandvars(r"%USERPROFILE%\platform-tools\adb.exe")):
        for p in glob.glob(pat):
            return p
    # 5. 系统 PATH 里的 adb（装过 Android SDK / platform-tools 的机器）
    import shutil
    w = shutil.which("adb")
    if w:
        return w
    # 6. 兜底：交给系统去 PATH 里找（找不到时 adb_utils.adb_ready() 会返回 False）
    return "adb"

ADB_PATH = _find_adb()

# 常见安卓模拟器 ADB 端口（自动探测连接，按顺序尝试）
# 端口 -> 模拟器名称
EMULATOR_PORTS = [
    ("127.0.0.1:5555", "雷电/蓝叠"),
    ("127.0.0.1:5557", "雷电(多开)"),
    ("127.0.0.1:7555", "MuMu"),
    ("127.0.0.1:62001", "夜神"),
    ("127.0.0.1:21503", "逍遥"),
    ("127.0.0.1:16384", "MuMu12"),
]

# 截图保存目录（本地临时）
def _app_dir():
    """返回可写的应用数据目录。
    打包成 exe 后，进度/截图应写在 exe 所在目录（而非只读的 _MEIPASS 临时目录）"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))

SCREENSHOT_DIR = os.path.join(_app_dir(), "screenshots")

# 进度记录文件（记录已刷完的章节编号，重启后可续刷）
PROGRESS_FILE = os.path.join(_app_dir(), "progress.txt")

# OCR 语言（中文简 + 英文）
OCR_LANG = ["ch_sim", "en"]

# 轮询间隔（秒）
POLL_INTERVAL = 2.0          # 检测弹窗/状态的间隔
POPUP_CHECK_COOLDOWN = 2.0   # 答题弹窗处理后的冷却时间

# 视频完成判定
# 当 OCR 识别到这些文字之一时，认为视频已播完/进入完成状态
COMPLETED_KEYWORDS = [
    "已完成", "完成", "恭喜", "任务点已完成",
    "重新播放", "重播", "再次观看",
]

# 播放结束的另一种判据：连续 N 帧屏幕几乎不变（画面卡住不动）
IDLE_FRAMES_THRESHOLD = 5      # 连续 N 帧无变化判定为卡住
IDLE_PIXEL_DIFF = 0.001        # 帧差异比例阈值

# 答题弹窗识别关键词
QUIZ_POPUP_KEYWORDS = [
    "单选题", "多选题", "判断题", "填空题", "简答题",
    "请选择", "请选出", "正确", "错误", "提交",
    "A.", "B.", "C.", "D.", "A、", "B、", "C、", "D、",
]

# 提交按钮文字
SUBMIT_KEYWORDS = ["提交", "确定", "确认", "交卷", "下一题"]

# 退出按钮（左上角返回箭头）—— 实测坐标
# 横屏 2400x1080: 返回箭头约 (195,165)
# 竖屏 1080x2400: 返回箭头约 (60,155)
BACK_ICON_LANDSCAPE = {"x_ratio": 0.081, "y_ratio": 0.153}  # 195/2400, 165/1080
BACK_ICON_PORTRAIT = {"x_ratio": 0.056, "y_ratio": 0.065}    # 60/1080, 155/2400

# 播放键（视频中央大播放键）—— 实测 (540, 1140) 竖屏 1080x2400
PLAY_BUTTON_PORTRAIT = {"x_ratio": 0.5, "y_ratio": 0.475}  # 540/1080, 1140/2400

# 下一节按钮 —— 通过 OCR 找文字更稳，这里是兜底坐标比例
NEXT_SECTION_KEYWORDS = ["下一节", "下一课", "下一个", "下一节视频"]

# 章节列表滚动参数
SCROLL_STEP_RATIO = 0.6   # 每次滚动屏幕高度的比例
SCROLL_SLEEP = 1.0        # 滚动后等待

# 多选穷举：最多选项数
MAX_OPTIONS = 4

# 完成某章节后，标记"已完成"用的关键词（用于跳过已完成的）
DONE_MARK_KEYWORDS = ["已完成", "已看完", "√"]


# ============================================================
# 新增：按「任务点颜色」驱动的刷课配置（实测于 1080x2400 / vivo V2162A）
# ============================================================

# ---- 章节列表左侧圆点颜色判定（HSV）----
# 实测：橙点 H=16 S=181 V=255  绿点 H=77 S=246 V=208  灰点无任何高饱和像素
DOT_SAT_MIN = 60          # 饱和度下限
DOT_VAL_MIN = 80          # 明度下限
DOT_MIN_PIXELS = 300      # 区域内彩色像素数超过此值才判定为「有彩色圆点」
DOT_ORANGE_H = (8, 28)    # 橙色色相区间 → 有未完成任务点，要做
DOT_GREEN_H = (60, 95)    # 绿色色相区间 → 已完成，跳过

# 圆点所在列的横向范围（相对屏幕宽度）
DOT_ROI_X_RATIO = (0.05, 0.125)
# 采样区域的垂直半高（相对屏幕高度）
DOT_ROI_HALF_H_RATIO = 0.015

# ---- 章节编号正则（同时支持 1.1 和 1.1.1）----
SECTION_NUM_RE = r"^\d+(?:\.\d+)+$"

# ---- 详情页任务点状态标签（控件树里读到的文字）----
TASK_LABEL_UNDONE = "任务点"
TASK_LABEL_DONE = "任务点已完成"

# ---- 课件类任务点的文件名后缀 ----
DOC_EXTS = (".pptx", ".ppt", ".pdf", ".docx", ".doc", ".xlsx", ".xls", ".txt")

# ---- 绝对不碰的任务点（做题一律跳过）----
SKIP_TASK_KEYWORDS = ("测验", "作业", "考试", "讨论", "问卷", "投票", "互评", "测验题")

# 课件打开后停留多少秒再退出
DOC_STAY_SECONDS = 10
# 课件等待加载的时间
DOC_LOAD_SECONDS = 4

# ---- 播放器（横屏）坐标，按横屏宽高比例 ----
PLAYER_BACK_RATIO = (0.079, 0.140)       # 左上返回箭头
PLAYER_SPEED_BTN_RATIO = (0.945, 0.928)  # 右下角"倍速"（20:9 手机实测）
PLAYER_SPEED_BTN_RATIO_169 = (0.959, 0.958)  # 16:9 横屏（雷电模拟器等）实测
# 倍速菜单各项中心点（点击"倍速"后从右侧弹出）
SPEED_MENU_RATIO = {
    "0.75x": (0.839, 0.160),
    "正常": (0.839, 0.330),
    "1.25x": (0.839, 0.498),
    "1.5x": (0.839, 0.670),
    "2x": (0.839, 0.837),
}
# 16:9 横屏（雷电模拟器 1920x1080）实测的倍速菜单
SPEED_MENU_RATIO_169 = {
    "0.75x": (0.877, 0.298),
    "正常": (0.877, 0.398),
    "1.25x": (0.877, 0.501),
    "1.5x": (0.877, 0.603),
    "2x": (0.877, 0.705),
}
TARGET_SPEED = "2x"          # 首选倍速
FALLBACK_SPEED = "正常"       # 2 倍速导致任务点没完成时降回这个

# 视频结尾判定：剩余多少秒内算播完
VIDEO_END_MARGIN = 3
# 播放过程中每隔多少秒检查一次
VIDEO_POLL_INTERVAL = 20
# 视频最多等待时长（秒），防止卡死无穷等；1:40:50 的课 2 倍速约需 3030 秒
VIDEO_MAX_WAIT = 9000
