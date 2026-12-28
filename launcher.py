# -*- coding: utf-8 -*-
"""Balloonist Win11 便携版启动器 v1.4 中文版。

双击「启动Balloonist.bat」后运行本文件：
- 单实例锁：重复双击只打开已运行实例的浏览器页面，不再启动第二个服务
  （避免两个服务共用同一 data 目录、任务库互相干扰）。
- 绑定空闲端口并把已绑定的 socket 直接交给 uvicorn，消除探活后被抢占的竞态。
- 健康检查绕过系统代理（127.0.0.1 不应走代理），通过后自动打开浏览器。
- 控制台输出同步写入 data/logs/ 下带时间戳的日志，方便排查时发回。
- Windows 下给 cv2.imread/imwrite 加中文路径兼容（原版多处用 cv2 读图，
  路径含中文时 OpenCV 在 Windows 上可能读不到而静默降级）。
图纸与数据只保存在本文件夹的 data 目录，默认不联网上传。
"""
import json
import os
import shutil
import socket
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
LOG_DIR = DATA_DIR / "logs"
LOCK_PATH = DATA_DIR / ".launcher.lock"
INSTANCE_PATH = DATA_DIR / ".instance.json"
VERSION = "1.1"

# 健康检查必须直连本机，不能走用户系统里可能配置的 HTTP 代理。
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ---------------------------------------------------------------- cv2 兼容
def apply_cv2_unicode_patch(force=False):
    """Windows 下让 cv2.imread/imwrite 支持含中文等非 ASCII 的路径。

    只在原函数失败时才走 imdecode/imencode 兜底，正常路径行为不变。
    """
    if os.name != "nt" and not force:
        return False
    try:
        import cv2
        import numpy as np
    except Exception:
        return False
    if getattr(cv2, "_balloonist_unicode_patch", False):
        return True
    orig_imread = cv2.imread
    orig_imwrite = cv2.imwrite

    def imread(filename, flags=cv2.IMREAD_COLOR):
        result = orig_imread(filename, flags)
        if result is not None:
            return result
        try:
            data = np.fromfile(str(filename), dtype=np.uint8)
            if data.size == 0:
                return None
            return cv2.imdecode(data, flags)
        except Exception:
            return None

    def imwrite(filename, img, params=None):
        try:
            if params is None:
                if orig_imwrite(filename, img):
                    return True
            elif orig_imwrite(filename, img, params):
                return True
        except Exception:
            pass
        try:
            ext = Path(str(filename)).suffix
            if not ext:
                return False
            ok, buf = cv2.imencode(ext, img, params if params is not None else [])
            if not ok:
                return False
            buf.tofile(str(filename))
            return True
        except Exception:
            return False

    cv2.imread = imread
    cv2.imwrite = imwrite
    cv2._balloonist_unicode_patch = True
    return True


# OCR 超时子进程由 multiprocessing spawn 拉起，会以 __mp_main__ 重新导入
# 本文件；在此应用补丁，保证子进程里的 cv2 读图同样兼容中文路径。
if __name__ == "__mp_main__":
    apply_cv2_unicode_patch()


# ---------------------------------------------------------------- 日志
class _Tee:
    """同时写控制台与日志文件；任一端失败都不影响另一端。"""

    def __init__(self, console, log_file):
        self._console = console
        self._log = log_file
        self.encoding = getattr(console, "encoding", "utf-8")

    def write(self, text):
        try:
            self._console.write(text)
        except Exception:
            pass
        try:
            self._log.write(text)
        except Exception:
            pass
        return len(text) if text else 0

    def flush(self):
        for stream in (self._console, self._log):
            try:
                stream.flush()
            except Exception:
                pass

    def isatty(self):
        try:
            return self._console.isatty()
        except Exception:
            return False

    def fileno(self):
        return self._console.fileno()


def setup_logging():
    """打开带时间戳的日志并清理旧日志（保留最近 20 个）。返回日志路径或 None。"""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        log_path = LOG_DIR / ("balloonist-%s.log" % stamp)
        log_file = open(log_path, "a", encoding="utf-8", errors="replace", buffering=1)
        sys.stdout = _Tee(sys.stdout, log_file)
        sys.stderr = _Tee(sys.stderr, log_file)
        try:
            logs = sorted(LOG_DIR.glob("balloonist-*.log"),
                          key=lambda p: p.stat().st_mtime, reverse=True)
            for old in logs[20:]:
                try:
                    old.unlink()
                except OSError:
                    pass
        except OSError:
            pass
        return log_path
    except OSError:
        return None


# ---------------------------------------------------------------- 单实例锁
class InstanceLock:
    """data/.launcher.lock 排他锁；进程退出（含崩溃/关窗口）后由系统自动释放。"""

    def __init__(self):
        self._file = None

    def acquire(self):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._file = open(LOCK_PATH, "a+b")
        try:
            if os.name == "nt":
                import msvcrt

                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._file.close()
            self._file = None
            return False
        return True

    def release(self):
        if self._file is not None:
            try:
                if os.name == "nt":
                    import msvcrt

                    self._file.seek(0)
                    msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                self._file.close()
            except OSError:
                pass
            self._file = None


def write_instance_info(port):
    try:
        INSTANCE_PATH.write_text(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "port": port,
                    "version": VERSION,
                    "started_at": datetime.now().isoformat(timespec="seconds"),
                }
            ),
            encoding="utf-8",
        )
    except OSError:
        pass


def clear_instance_info():
    try:
        info = json.loads(INSTANCE_PATH.read_text(encoding="utf-8"))
        if info.get("pid") == os.getpid():
            INSTANCE_PATH.unlink()
    except Exception:
        pass


def read_instance_port():
    try:
        info = json.loads(INSTANCE_PATH.read_text(encoding="utf-8"))
        port = int(info.get("port") or 0)
        return port if 0 < port < 65536 else None
    except Exception:
        return None


def health_ok(port, timeout=3):
    try:
        with _NO_PROXY_OPENER.open(
            "http://127.0.0.1:%d/api/health" % port, timeout=timeout
        ) as resp:
            return resp.status == 200
    except Exception:
        return False


def handle_existing_instance(wait_seconds=90):
    """已有实例在运行（或正在启动）：等它就绪后只打开浏览器。"""
    print("检测到 Balloonist 已经在运行，不再启动第二个服务。")
    deadline = time.time() + wait_seconds
    port = None
    while time.time() < deadline:
        port = read_instance_port()
        if port and health_ok(port):
            url = "http://127.0.0.1:%d" % port
            print("正在打开已运行实例的页面：%s" % url)
            if not webbrowser.open(url):
                print("浏览器没有自动打开，请手动复制上面的地址到浏览器。")
            return 0
        time.sleep(1)
    print("已运行实例在 %d 秒内没有响应，可能还在首次启动（杀毒扫描）" % wait_seconds)
    print("或已经卡住。请先看先前那个黑色窗口；如需重启，先关闭它再重新双击启动。")
    if port:
        print("也可以手动打开浏览器访问：http://127.0.0.1:%d" % port)
    return 2


# ---------------------------------------------------------------- 端口
def bind_free_port(start=8000, end=8020):
    """绑定空闲端口并保留 socket，交给 uvicorn 直接使用（无竞态窗口）。"""
    for port in range(start, end + 1):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", port))
            sock.listen(2048)
            return sock, port
        except OSError:
            sock.close()
            continue
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(2048)
    return sock, sock.getsockname()[1]


def open_browser_when_ready(port, stop_event):
    url = "http://127.0.0.1:%d" % port
    started = time.time()
    reminded = False
    while not stop_event.is_set():
        if health_ok(port):
            print("")
            print("=" * 60)
            print("Balloonist 已启动，正在打开浏览器：%s" % url)
            print("如果浏览器没有自动打开，请手动复制上面的地址到浏览器。")
            print("使用期间请不要关闭这个黑色窗口；用完后关闭窗口即停止。")
            print("=" * 60)
            print("")
            if not webbrowser.open(url):
                print("浏览器没有自动打开，请手动复制上面的地址到浏览器。")
            return
        if not reminded and time.time() - started > 180:
            reminded = True
            print("仍在启动中（首次运行杀毒扫描可能较慢），请再等一会儿；")
            print("也可以手动打开浏览器访问：%s" % url)
        stop_event.wait(1)


# ---------------------------------------------------------------- 环境检查
def check_environment():
    """返回致命问题说明（字符串）或 None；非致命问题直接打印提醒。"""
    # data 必须可写（解压到 Program Files 等只读位置时提前说清，而不是启动后报错）
    try:
        for rel in ("uploads", "outputs", "outputs/ocr-cache", "logs"):
            (DATA_DIR / rel).mkdir(parents=True, exist_ok=True)
        probe = DATA_DIR / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        return (
            "data 目录不可写（%s）。\n"
            "请把整个文件夹移到你有写入权限的位置，如 D:\\Balloonist，"
            "不要放在 Program Files 或压缩包里直接运行。" % exc
        )
    root_str = str(ROOT)
    try:
        root_str.encode("gbk")
    except UnicodeEncodeError:
        print("警告：当前文件夹路径含中文系统代码页之外的字符（如 emoji/生僻字），")
        print("      部分识别组件可能读不到文件。强烈建议移到如 D:\\Balloonist 再运行。")
    if any(ord(ch) > 127 for ch in root_str):
        print("提醒：当前文件夹路径含中文。已做兼容处理，一般可正常使用；")
        print("      如识别异常，把文件夹移到如 D:\\Balloonist 这类英文短路径最稳。")
    if len(root_str) > 180:
        print("提醒：当前文件夹路径较长（%d 字符），可能触发 Windows 路径长度限制；" % len(root_str))
        print("      建议移到如 D:\\Balloonist 这类短路径。")
    try:
        free_gb = shutil.disk_usage(str(ROOT)).free / (1024 ** 3)
        if free_gb < 1:
            print("提醒：当前磁盘剩余空间不足 1 GB（约 %.2f GB），" % free_gb)
            print("      上传大图纸或导出时可能失败，请先清理磁盘。")
    except OSError:
        pass
    return None


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    os.chdir(ROOT)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    # 原版开源离线模式：免登录、本地 RapidOCR、本地任务后端。
    # 强制设置，避免外部环境变量或残留 .env 把便携版带偏到 SaaS/Celery 模式。
    os.environ["DEPLOYMENT_EDITION"] = "oss"
    os.environ["AUTH_REQUIRED"] = "false"
    os.environ["AUTH_MODE"] = "none"
    os.environ["DEFAULT_OCR_PROVIDER"] = "rapidocr"
    os.environ["JOB_EXECUTION_BACKEND"] = "local"
    os.environ["APP_EXTENSION_MODULE"] = ""
    os.environ["PILOT_REVIEW_ONLY"] = "false"
    os.environ["SESSION_COOKIE_SECURE"] = "false"
    os.environ["RECOGNITION_ENGINE"] = "legacy"
    os.environ["DETECTOR_PROVIDER"] = "paddlex"
    # 云端 key/端点类变量设为空占位：挡住机器全局环境与包根残留 .env
    # 悄悄点亮云 OCR/VLM。页面里配置的 key 存在 data/model-settings.json，
    # 启动时由原版 runtime_settings 回填，不受影响。
    for _name in (
        "SILICONFLOW_API_KEY", "BAIDU_OCR_API_KEY", "BAIDU_OCR_SECRET_KEY",
        "BAIDU_OCR_ACCESS_TOKEN", "BAIDU_OCR_ENDPOINT", "ALIYUN_OCR_APPCODE",
        "ALIYUN_OCR_ENDPOINT", "ROBOFLOW_API_KEY", "VLM_BASE_URL",
        "VLM_API_KEY", "VLM_MODEL", "API_KEY", "DATABASE_URL",
        "MINIO_ENDPOINT", "MINIO_ACCESS_KEY", "MINIO_SECRET_KEY",
        "WECHAT_APP_ID", "WECHAT_APP_SECRET", "WEB_APP_ID", "WEB_SECRET",
        "USER_CENTER_URL", "USER_CENTER_CLIENT_ID", "USER_CENTER_CLIENT_SECRET",
    ):
        os.environ[_name] = ""
    os.environ["VLM_CROP_REREAD"] = "off"
    os.environ.setdefault("PYTHONUTF8", "1")

    log_path = setup_logging()
    fatal = check_environment()
    print("=" * 60)
    print("Balloonist 工程图纸气泡标注（Win11 便携版 v%s）" % VERSION)
    if log_path:
        print("日志文件：%s" % log_path)
    if fatal:
        print("启动失败：" + fatal)
        return 1

    lock = InstanceLock()
    try:
        if not lock.acquire():
            return handle_existing_instance()

        apply_cv2_unicode_patch()
        sock, port = bind_free_port()
        write_instance_info(port)
        print("本地地址：http://127.0.0.1:%d" % port)
        if port != 8000:
            print("提示：8000 端口被占用，已自动改用 %d 端口。" % port)
        print("正在启动，首次启动约需 10-30 秒（杀毒扫描时可能更久），请稍候……")
        print("=" * 60)

        stop_event = threading.Event()
        threading.Thread(
            target=open_browser_when_ready, args=(port, stop_event), daemon=True
        ).start()

        import uvicorn
        from app.main import app as _app
        from starlette.middleware.trustedhost import TrustedHostMiddleware

        # 只接受 Host 为 127.0.0.1/localhost 的请求，防恶意网页经
        # DNS rebinding 触达本地免登录服务（启动层包装，不改原版代码）。
        wrapped_app = TrustedHostMiddleware(
            _app, allowed_hosts=["127.0.0.1", "localhost"]
        )
        config = uvicorn.Config(
            wrapped_app, host="127.0.0.1", port=port, log_level="info"
        )
        server = uvicorn.Server(config)
        try:
            server.run(sockets=[sock])
        finally:
            stop_event.set()
            try:
                sock.close()
            except OSError:
                pass
        return 0
    finally:
        clear_instance_info()
        lock.release()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已停止。")
        sys.exit(0)
    except SystemExit as exc:
        if exc.code not in (0, None):
            print("")
            print("Balloonist 启动失败（退出码 %s）。" % exc.code)
            print("请看上方日志与 data\\logs 里的日志文件，截图或发回日志即可定位。")
        raise
    except Exception:
        print("")
        print("=" * 60)
        print("启动失败，错误信息如下（截图或把 data\\logs 里的日志发回即可定位）：")
        print("=" * 60)
        traceback.print_exc()
        print("")
        print("常见处理：")
        print("1. 报错提到缺少 DLL（如 msvcp140.dll / vcruntime140.dll）：")
        print("   本包已在 python 文件夹内自带运行库，多半是解压不完整或")
        print("   杀毒软件隔离了 DLL，请完整重新解压并加入信任/白名单后重试。")
        print("2. 杀毒软件拦截 python.exe：把本文件夹加入信任/白名单后重试。")
        print("3. 文件夹路径太深或含特殊符号：把整个文件夹移到如 D:\\Balloonist 再试。")
        print("4. 确认压缩包已完整解压，不要直接在压缩包里双击启动。")
        sys.exit(1)
