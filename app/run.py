# !/usr/bin/env python3
# -*- coding: utf-8 -*-
from flask import (
    json,
    Flask,
    url_for,
    session,
    jsonify,
    request,
    redirect,
    Response,
    render_template,
    send_from_directory,
    stream_with_context,
)
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from concurrent.futures import ThreadPoolExecutor, as_completed
from sdk.cloudsaver import CloudSaver
from sdk.pansou import PanSou
from datetime import timedelta
import subprocess
import requests
import hashlib
import logging
import traceback
import base64
import sys
import os
import re

parent_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, parent_dir)
from quark_auto_save import Quark, Config, MagicRename

print(
    r"""
   ____    ___   _____
  / __ \  /   | / ___/
 / / / / / /| | \__ \
/ /_/ / / ___ |___/ /
\___\_\/_/  |_/____/

-- Quark-Auto-Save --
 """
)
sys.stdout.flush()


def get_app_ver():
    """获取应用版本"""
    try:
        with open("build.json", "r") as f:
            build_info = json.loads(f.read())
            BUILD_SHA = build_info["BUILD_SHA"]
            BUILD_TAG = build_info["BUILD_TAG"]
    except Exception as e:
        BUILD_SHA = os.getenv("BUILD_SHA", "")
        BUILD_TAG = os.getenv("BUILD_TAG", "")
    if BUILD_TAG[:1] == "v":
        return BUILD_TAG
    elif BUILD_SHA:
        return f"{BUILD_TAG}({BUILD_SHA[:7]})"
    else:
        return "dev"


# 文件路径
PYTHON_PATH = "python3" if os.path.exists("/usr/bin/python3") else "python"
SCRIPT_PATH = os.environ.get("SCRIPT_PATH", "./quark_auto_save.py")
CONFIG_PATH = os.environ.get("CONFIG_PATH", "./config/quark_config.json")
PLUGIN_FLAGS = os.environ.get("PLUGIN_FLAGS", "")
DEBUG = os.environ.get("DEBUG", "false").lower() == "true"
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = os.environ.get("PORT", 5005)
TASK_TIMEOUT = int(os.environ.get("TASK_TIMEOUT", 1800))

config_data = {}
task_plugins_config_default = {}

app = Flask(__name__)
app.config["APP_VERSION"] = get_app_ver()
app.secret_key = "ca943f6db6dd34823d36ab08d8d6f65d"
app.config["SESSION_COOKIE_NAME"] = "QUARK_AUTO_SAVE_SESSION"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=31)
app.json.ensure_ascii = False
app.json.sort_keys = False
app.jinja_env.variable_start_string = "[["
app.jinja_env.variable_end_string = "]]"

scheduler = BackgroundScheduler()
logging.basicConfig(
    level=logging.DEBUG if DEBUG else logging.INFO,
    format="[%(asctime)s][%(levelname)s] %(message)s",
    datefmt="%m-%d %H:%M:%S",
)
# 过滤werkzeug日志输出
if not DEBUG:
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    logging.getLogger("apscheduler").setLevel(logging.ERROR)
    sys.modules["flask.cli"].show_server_banner = lambda *x: None


def gen_md5(string):
    md5 = hashlib.md5()
    md5.update(string.encode("utf-8"))
    return md5.hexdigest()


def get_login_token():
    username = config_data["webui"]["username"]
    password = config_data["webui"]["password"]
    return gen_md5(f"token{username}{password}+-*/")[8:24]


def is_login():
    login_token = get_login_token()
    if session.get("token") == login_token or request.args.get("token") == login_token:
        return True
    else:
        return False


# 设置icon
@app.route("/favicon.ico")
def favicon():
    return send_from_directory(
        os.path.join(app.root_path, "static"),
        "favicon.ico",
        mimetype="image/vnd.microsoft.icon",
    )


# 登录页面
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = config_data["webui"]["username"]
        password = config_data["webui"]["password"]
        # 验证用户名和密码
        if (username == request.form.get("username")) and (
            password == request.form.get("password")
        ):
            logging.info(f">>> 用户 {username} 登录成功")
            session.permanent = True
            session["token"] = get_login_token()
            return redirect(url_for("index"))
        else:
            logging.info(f">>> 用户 {username} 登录失败")
            return render_template("login.html", message="登录失败")

    if is_login():
        return redirect(url_for("index"))
    return render_template("login.html", error=None)


# 退出登录
@app.route("/logout")
def logout():
    session.pop("token", None)
    return redirect(url_for("login"))


# 管理页面
@app.route("/")
def index():
    if not is_login():
        return redirect(url_for("login"))
    return render_template(
        "index.html", version=app.config["APP_VERSION"], plugin_flags=PLUGIN_FLAGS
    )


# 获取配置数据
@app.route("/data")
def get_data():
    if not is_login():
        return jsonify({"success": False, "message": "未登录"})
    data = Config.read_json(CONFIG_PATH)
    del data["webui"]
    data["api_token"] = get_login_token()
    data["task_plugins_config_default"] = task_plugins_config_default
    return jsonify({"success": True, "data": data})


# 更新数据
@app.route("/update", methods=["POST"])
def update():
    global config_data
    if not is_login():
        return jsonify({"success": False, "message": "未登录"})
    # 使用允许列表防止批量赋值攻击
    allowed_keys = ["cookie", "crontab", "push_config", "tasklist",
                    "magic_regex", "plugins", "source"]
    for key, value in request.json.items():
        if key in allowed_keys:
            config_data.update({key: value})
    Config.write_json(CONFIG_PATH, config_data)
    # 重新加载定时任务；后台轮询随 push_config 开关刷新
    reload_tasks()
    logging.info(">>> 配置更新成功")
    return jsonify({"success": True, "message": "配置更新成功"})


# 处理运行脚本请求
@app.route("/run_script_now", methods=["POST"])
def run_script_now():
    if not is_login():
        return jsonify({"success": False, "message": "未登录"})
    tasklist = request.json.get("tasklist", [])
    command = [PYTHON_PATH, "-u", SCRIPT_PATH, CONFIG_PATH]
    logging.info(
        f">>> 手动运行任务 [{tasklist[0].get('taskname') if len(tasklist)>0 else 'ALL'}] 开始执行..."
    )

    def generate_output():
        # 设置环境变量
        process_env = os.environ.copy()
        process_env["PYTHONIOENCODING"] = "utf-8"
        if request.json.get("quark_test"):
            process_env["QUARK_TEST"] = "true"
            process_env["COOKIE"] = json.dumps(
                request.json.get("cookie", []), ensure_ascii=False
            )
            process_env["PUSH_CONFIG"] = json.dumps(
                request.json.get("push_config", {}), ensure_ascii=False
            )
        if tasklist:
            process_env["TASKLIST"] = json.dumps(tasklist, ensure_ascii=False)
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            universal_newlines=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=process_env,
        )
        try:
            for line in iter(process.stdout.readline, ""):
                logging.info(line.strip())
                yield f"data: {line}\n\n"
            yield "data: [DONE]\n\n"
        finally:
            process.stdout.close()
            process.wait()

    return Response(
        stream_with_context(generate_output()),
        content_type="text/event-stream;charset=utf-8",
    )


@app.route("/task_suggestions")
def get_task_suggestions():
    if not is_login():
        return jsonify({"success": False, "message": "未登录"})
    query = request.args.get("q", "").lower()
    deep = request.args.get("d", "").lower()
    cs_data = config_data.get("source", {}).get("cloudsaver", {})
    ps_data = config_data.get("source", {}).get("pansou", {})

    def cs_search():
        if (
            cs_data.get("server")
            and cs_data.get("username")
            and cs_data.get("password")
        ):
            cs = CloudSaver(cs_data.get("server"))
            cs.set_auth(
                cs_data.get("username", ""),
                cs_data.get("password", ""),
                cs_data.get("token", ""),
            )
            search = cs.auto_login_search(query)
            if search.get("success"):
                if search.get("new_token"):
                    cs_data["token"] = search.get("new_token")
                    Config.write_json(CONFIG_PATH, config_data)
                search_results = cs.clean_search_results(search.get("data"))
                return search_results
        return []

    def ps_search():
        if ps_data.get("server"):
            ps = PanSou(ps_data.get("server"))
            return ps.search(query, deep == "1")
        return []

    try:
        search_results = []
        with ThreadPoolExecutor(max_workers=3) as executor:
            features = []
            if str(cs_data.get("enable", "true")).lower() == "true":
                features.append(executor.submit(cs_search))
            if str(ps_data.get("enable", "true")).lower() == "true":
                features.append(executor.submit(ps_search))
            for future in as_completed(features):
                result = future.result()
                search_results.extend(result)

        # 按时间排序并去重
        results = []
        link_array = []
        search_results.sort(key=lambda x: x.get("datetime", ""), reverse=True)
        for item in search_results:
            url = item.get("shareurl", "")
            if url != "" and url not in link_array:
                link_array.append(url)
                results.append(item)

        return jsonify({"success": True, "data": results})
    except Exception as e:
        return jsonify({"success": True, "message": f"error: {str(e)}"})


@app.route("/get_share_detail", methods=["POST"])
def get_share_detail():
    if not is_login():
        return jsonify({"success": False, "message": "未登录"})
    shareurl = request.json.get("shareurl", "")
    stoken = request.json.get("stoken", "")
    account = Quark()
    pwd_id, passcode, pdir_fid, paths = account.extract_url(shareurl)
    if not stoken:
        get_stoken = account.get_stoken(pwd_id, passcode)
        if get_stoken.get("status") == 200:
            stoken = get_stoken["data"]["stoken"]
        else:
            return jsonify(
                {"success": False, "data": {"error": get_stoken.get("message")}}
            )
    share_detail = account.get_detail(
        pwd_id, stoken, pdir_fid, _fetch_share=1, fetch_share_full_path=1
    )

    if share_detail.get("code") != 0:
        return jsonify(
            {"success": False, "data": {"error": share_detail.get("message")}}
        )

    data = share_detail["data"]
    data["paths"] = [
        {"fid": i["fid"], "name": i["file_name"]}
        for i in share_detail["data"].get("full_path", [])
    ] or paths
    data["stoken"] = stoken

    # 过滤 01x.mp4 类型无效视频格式
    if os.getenv("FILTER_INVALID_VIDEO", "true") == "true":
        for share_file in data["list"]:
            if (
                share_file["file_name"].lower().endswith((".mp4", ".mkv"))
                and not share_file["dir"]
                and share_file["obj_category"] != "video"
            ):
                return jsonify({"success": False, "data": {"error": "无效视频格式"}})

    # 正则处理预览
    def preview_regex(data):
        task = request.json.get("task", {})
        magic_regex = request.json.get("magic_regex", {})
        mr = MagicRename(magic_regex)
        mr.set_taskname(task.get("taskname", ""))
        account = Quark(config_data["cookie"][0])
        get_fids = account.get_fids([task.get("savepath", "")])
        if get_fids:
            dir_file_list = account.ls_dir(get_fids[0]["fid"])["data"]["list"]
            dir_filename_list = [dir_file["file_name"] for dir_file in dir_file_list]
        else:
            dir_file_list = []
            dir_filename_list = []

        pattern, replace = mr.magic_regex_conv(
            task.get("pattern", ""), task.get("replace", "")
        )
        for share_file in data["list"]:
            search_pattern = (
                task["update_subdir"]
                if share_file["dir"] and task.get("update_subdir")
                else pattern
            )
            if re.search(search_pattern, share_file["file_name"]):
                # 文件名重命名，目录不重命名
                file_name_re = (
                    share_file["file_name"]
                    if share_file["dir"]
                    else mr.sub(pattern, replace, share_file["file_name"])
                )
                if file_name_saved := mr.is_exists(
                    file_name_re,
                    dir_filename_list,
                    (task.get("ignore_extension") and not share_file["dir"]),
                ):
                    share_file["file_name_saved"] = file_name_saved
                else:
                    share_file["file_name_re"] = file_name_re

        # 文件列表排序
        if re.search(r"\{I+\}", replace):
            mr.set_dir_file_list(dir_file_list, replace)
            mr.sort_file_list(data["list"])

    if request.json.get("task"):
        preview_regex(data)

    return jsonify({"success": True, "data": data})


@app.route("/get_savepath_detail")
def get_savepath_detail():
    if not is_login():
        return jsonify({"success": False, "message": "未登录"})
    try:
        if fid := request.args.get("fid", None):
            file_list = _get_file_list(fid=fid)
        elif path := request.args.get("path", "/"):
            file_list = _get_file_list(path=path)
        return jsonify({"success": True, "data": file_list})
    except Exception as e:
        return jsonify({"success": False, "data": {"error": str(e)}})


def _get_file_list(fid: str = None, path: str = None):
    account = Quark(config_data["cookie"][0])
    paths = []
    if path and not fid:
        path = re.sub(r"/+", "/", path)
        if path == "/":
            fid = 0
        else:
            dir_names = path.split("/")
            if dir_names[0] == "":
                dir_names.pop(0)
            path_fids = []
            current_path = ""
            for dir_name in dir_names:
                current_path += "/" + dir_name
                path_fids.append(current_path)
            if get_fids := account.get_fids(path_fids):
                fid = get_fids[-1]["fid"]
                paths = [
                    {"fid": get_fid["fid"], "name": dir_name}
                    for get_fid, dir_name in zip(get_fids, dir_names)
                ]
            else:
                raise FileNotFoundError("获取fid失败")
    file_list = {
        "fid": fid,
        "list": account.ls_dir(fid)["data"]["list"],
        "paths": paths,
    }
    return file_list


def _path_to_fid(path):
    """根据路径获取文件的fid"""
    if not path:
        raise ValueError("路径不能为空")
    path = re.sub(r"/+", "/", path)
    if path == "/":
        return 0
    file_list = _get_file_list(None, os.path.dirname(path))
    for file in file_list["list"]:
        if file["file_name"] == os.path.basename(path):
            return file["fid"]
    raise FileNotFoundError(f"未找到文件: {path}")


@app.route("/delete_file", methods=["POST"])
def delete_file():
    if not is_login():
        return jsonify({"success": False, "message": "未登录"})
    try:
        fid = request.json.get("fid") or _path_to_fid(request.json.get("path"))
        if fid:
            account = Quark(config_data["cookie"][0])
            response = account.delete([fid])
            response["success"] = response["code"] == 0
            return jsonify(response)
        else:
            raise ValueError("缺失必要字段: fid 或 path")
    except Exception as e:
        return jsonify({"success": False, "message": str(e)})


@app.route("/rename_file", methods=["POST"])
def rename_file():
    if not is_login():
        return jsonify({"success": False, "message": "未登录"})
    try:
        fid = request.json.get("fid") or _path_to_fid(request.json.get("path"))
        file_name = request.json.get("file_name")
        if fid and file_name:
            account = Quark(config_data["cookie"][0])
            response = account.rename(fid, file_name)
            response["success"] = response["code"] == 0
            return jsonify(response)
        else:
            raise ValueError("缺失必要字段: fid, file_name")
    except Exception as e:
        return jsonify({"success": False, "message": str(e)})


# ================================================================
# Cookie 快速获取：扫码登录 / 校验
# ================================================================
@app.route("/api/cookie/qrcode/start", methods=["POST"])
def cookie_qrcode_start():
    if not is_login():
        return jsonify({"success": False, "message": "未登录"}), 401
    try:
        from sdk.quark_qrlogin import start_qrlogin

        data = start_qrlogin()
        return jsonify({"success": True, "data": data})
    except Exception as e:
        logging.exception("扫码启动失败")
        return jsonify({"success": False, "message": str(e)})


@app.route("/api/cookie/qrcode/poll", methods=["GET", "POST"])
def cookie_qrcode_poll():
    if not is_login():
        return jsonify({"success": False, "message": "未登录"}), 401
    body = request.json if request.method == "POST" else None
    body = body or {}
    token = request.args.get("token") or body.get("token") or ""
    req_id = request.args.get("req_id") or body.get("req_id") or ""
    if not token:
        return jsonify({"success": False, "message": "缺少 token"})
    try:
        from sdk.quark_qrlogin import poll_qrlogin

        data = poll_qrlogin(token, req_id)
        return jsonify({"success": True, "data": data})
    except Exception as e:
        logging.exception("扫码轮询失败")
        return jsonify({"success": False, "message": str(e)})


@app.route("/api/cookie/validate", methods=["POST"])
def cookie_validate():
    if not is_login():
        return jsonify({"success": False, "message": "未登录"}), 401
    body = request.json or {}
    cookie = body.get("cookie") or ""
    try:
        from sdk.quark_qrlogin import extract_cookie_from_text, validate_cookie

        cookie = extract_cookie_from_text(cookie) or cookie
        ok, info = validate_cookie(cookie)
        return jsonify({"success": ok, "data": {"cookie": cookie, **info}, "message": info.get("message", "")})
    except Exception as e:
        return jsonify({"success": False, "message": str(e)})


def _make_aria2_client():
    """按当前配置构造 Aria2 客户端（供 WebUI 下载列表使用）."""
    if parent_dir not in sys.path:
        sys.path.insert(0, parent_dir)
    from plugins.aria2 import Aria2

    cfg = (config_data.get("plugins") or {}).get("aria2") or {}
    host_port = (cfg.get("host_port") or "").strip()
    if not host_port:
        return None, "未配置插件 aria2.host_port（系统配置 → 插件 → aria2）"
    client = Aria2(
        quiet=True,
        host_port=host_port,
        secret=cfg.get("secret") or "",
        dir=cfg.get("dir") or "/Downloads",
    )
    if not client.is_active:
        return None, f"无法连接 Aria2 RPC: {host_port}"
    return client, None


def _aria2_json(ok, data=None, message="", code=200):
    body = {"success": ok}
    if message:
        body["message"] = message
    if data is not None:
        body["data"] = data
    return jsonify(body), code


# Aria2 下载列表（内置 Web）
@app.route("/api/aria2/downloads", methods=["GET"])
def aria2_downloads():
    if not is_login():
        return _aria2_json(False, message="未登录", code=401)
    client, err = _make_aria2_client()
    if err:
        return _aria2_json(False, message=err)
    try:
        return _aria2_json(True, data=client.get_downloads())
    except Exception as e:
        return _aria2_json(False, message=str(e))


@app.route("/api/aria2/action", methods=["POST"])
def aria2_action():
    if not is_login():
        return _aria2_json(False, message="未登录", code=401)
    body = request.json or {}
    action = (body.get("action") or "").strip()
    gid = (body.get("gid") or "").strip()
    if not action:
        return _aria2_json(False, message="缺少 action")
    # pauseAll / unpauseAll 不需要 gid；其余需要
    if action.lower() not in ("pauseall", "pause_all", "unpauseall", "unpause_all", "resumeall") and not gid:
        return _aria2_json(False, message="缺少 gid")
    client, err = _make_aria2_client()
    if err:
        return _aria2_json(False, message=err)
    try:
        result, action_err = client.do_action(action, gid or None)
        if action_err:
            return _aria2_json(False, message=action_err)
        return _aria2_json(True, data=result)
    except Exception as e:
        return _aria2_json(False, message=str(e))


# 添加任务接口
@app.route("/api/add_task", methods=["POST"])
def add_task():
    global config_data
    # 验证token
    if not is_login():
        return jsonify({"success": False, "code": 1, "message": "未登录"}), 401
    # 必选字段
    request_data = request.json
    required_fields = ["taskname", "shareurl", "savepath"]
    for field in required_fields:
        if field not in request_data or not request_data[field]:
            return (
                jsonify(
                    {"success": False, "code": 2, "message": f"缺少必要字段: {field}"}
                ),
                400,
            )
    if not request_data.get("addition"):
        request_data["addition"] = task_plugins_config_default
    # 添加任务
    config_data["tasklist"].append(request_data)
    Config.write_json(CONFIG_PATH, config_data)
    logging.info(f">>> 通过API添加任务: {request_data['taskname']}")
    return jsonify(
        {"success": True, "code": 0, "message": "任务添加成功", "data": request_data}
    )


# 定时任务执行的函数
def run_python(args):
    logging.info(f">>> 定时运行任务")
    try:
        result = subprocess.run(
            f"{PYTHON_PATH} {args}",
            shell=True,
            timeout=TASK_TIMEOUT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        # 输出执行日志
        if result.stdout:
            for line in result.stdout.strip().split("\n"):
                if line.strip():
                    logging.info(line)

        if result.returncode == 0:
            logging.info(f">>> 任务执行成功")
        else:
            logging.error(f">>> 任务执行失败，返回码: {result.returncode}")
            if result.stderr:
                logging.error(f"错误信息: {result.stderr[:500]}")
    except subprocess.TimeoutExpired as e:
        logging.error(f">>> 任务执行超时(>{TASK_TIMEOUT}s)，强制终止")
    except Exception as e:
        logging.error(f">>> 任务执行异常: {str(e)}")
        logging.error(traceback.format_exc())
    finally:
        # 确保函数能够正常返回
        logging.debug(f">>> run_python 函数执行完成")


def _push_flag(name, default=True):
    val = (config_data.get("push_config") or {}).get(name, default)
    if val is None:
        return default
    return str(val).lower() not in ("false", "0", "no", "off", "")


def _send_push_notify(title, body):
    """Web 进程内发送推送（完成下载通知用）."""
    try:
        import notify

        if config_data.get("push_config"):
            notify.push_config.update(config_data["push_config"])
            notify.push_config["CONSOLE"] = notify.push_config.get("CONSOLE", True)
        notify.send(title, body)
        logging.info(f">>> 推送通知: {title}")
    except Exception as e:
        logging.warning(f">>> 推送通知失败: {e}")


def _refresh_media_after_download(completed_items):
    """下载完成后按任务名/路径刷 Emby、Plex（需插件已配置）."""
    if not completed_items or not _push_flag("ARIA2_COMPLETE_REFRESH_MEDIA", True):
        return
    plugins_cfg = config_data.get("plugins") or {}
    tasknames = sorted(
        {i.get("taskname") for i in completed_items if i.get("taskname")}
    )
    savepaths = sorted(
        {i.get("savepath") for i in completed_items if i.get("savepath")}
    )
    # Emby：按任务名搜索并刷新
    emby_cfg = plugins_cfg.get("emby") or {}
    if emby_cfg.get("url") and emby_cfg.get("token"):
        try:
            if parent_dir not in sys.path:
                sys.path.insert(0, parent_dir)
            from plugins.emby import Emby

            emby = Emby(**emby_cfg)
            if emby.is_active:
                for name in tasknames:
                    mid = emby.search(name)
                    if mid:
                        emby.refresh(mid)
                if not tasknames:
                    logging.info(">>> Emby：无 taskname，跳过按名刷新")
        except Exception as e:
            logging.warning(f">>> Emby 刷新失败: {e}")
    # Plex：按 savepath 刷新
    plex_cfg = plugins_cfg.get("plex") or {}
    if plex_cfg.get("url") and plex_cfg.get("token") and plex_cfg.get("quark_root_path"):
        try:
            if parent_dir not in sys.path:
                sys.path.insert(0, parent_dir)
            from plugins.plex import Plex

            plex = Plex(**plex_cfg)
            if plex.is_active:
                plex._libraries = plex._get_libraries()
                for sp in savepaths:
                    full = os.path.normpath(
                        os.path.join(
                            plex.quark_root_path, str(sp).lstrip("/")
                        )
                    ).replace("\\", "/")
                    plex.refresh(full)
                if not savepaths and tasknames:
                    # 无路径时至少刷根
                    plex.refresh(
                        os.path.normpath(plex.quark_root_path).replace("\\", "/")
                    )
        except Exception as e:
            logging.warning(f">>> Plex 刷新失败: {e}")


def poll_aria2_complete_notify():
    """轮询 Aria2 待完成下载，发送完成/失败通知，并可选刷新媒体库."""
    need_notify = _push_flag("ARIA2_DOWNLOAD_COMPLETE_NOTIFY", True)
    need_refresh = _push_flag("ARIA2_COMPLETE_REFRESH_MEDIA", True)
    if not need_notify and not need_refresh:
        return
    try:
        if parent_dir not in sys.path:
            sys.path.insert(0, parent_dir)
        from plugins.aria2 import _load_pending, _save_pending
    except Exception as e:
        logging.debug(f"aria2 pending 模块不可用: {e}")
        return

    pending = _load_pending()
    if not pending:
        return
    client, err = _make_aria2_client()
    if err or not client:
        return

    remain = []
    completed_ok_lines = []
    completed_err = []
    completed_items = []
    for item in pending:
        gid = item.get("gid")
        if not gid:
            continue
        status = client.tell_status(gid)
        name = item.get("name") or gid
        taskname = item.get("taskname") or ""
        if not status:
            try:
                from datetime import datetime, timedelta

                added_at = datetime.fromisoformat(item.get("added_at", ""))
                if datetime.now() - added_at < timedelta(hours=48):
                    remain.append(item)
            except Exception:
                remain.append(item)
            continue
        st = (status.get("status") or "").lower()
        if st == "complete":
            completed_ok_lines.append(
                f"• {name}" + (f"（{taskname}）" if taskname else "")
            )
            completed_items.append(item)
        elif st in ("error", "removed"):
            err_msg = status.get("errorMessage") or st
            completed_err.append(f"• {name}: {err_msg}")
        else:
            remain.append(item)

    _save_pending(remain)
    if need_notify and completed_ok_lines:
        try:
            from quark_auto_save import format_notify, notify_title

            body = format_notify(
                "下载完成",
                {"数量": f"{len(completed_ok_lines)} 个"},
                items=[
                    re.sub(r"^•\s*", "", x) for x in completed_ok_lines
                ],
                max_items=20,
            )
            title = notify_title("下载完成")
        except Exception:
            title = "夸克转存 · 下载完成"
            body = (
                f"下载完成\n· 数量：{len(completed_ok_lines)} 个\n"
                + "\n".join(completed_ok_lines[:20])
            )
        _send_push_notify(title, body)
    if need_notify and completed_err:
        try:
            from quark_auto_save import format_notify, notify_title

            body = format_notify(
                "下载失败",
                {"数量": f"{len(completed_err)} 个"},
                items=[re.sub(r"^•\s*", "", x) for x in completed_err],
                max_items=20,
            )
            title = notify_title("下载失败")
        except Exception:
            title = "夸克转存 · 下载失败"
            body = (
                f"下载失败\n· 数量：{len(completed_err)} 个\n"
                + "\n".join(completed_err[:20])
            )
        _send_push_notify(title, body)
    if completed_items:
        _refresh_media_after_download(completed_items)


_COOKIE_CHECK_STATE = {"last_fail_key": "", "last_notify_ts": 0}


def poll_cookie_expire_notify():
    """定期检查转存账号 Cookie，失效则推送（防抖 6h）."""
    if not _push_flag("COOKIE_EXPIRE_NOTIFY", True):
        return
    cookies = config_data.get("cookie") or []
    if isinstance(cookies, str):
        cookies = [cookies]
    if not cookies or not str(cookies[0]).strip():
        return
    cookie0 = str(cookies[0]).strip()
    if "__uid" not in cookie0:
        return
    try:
        from sdk.quark_qrlogin import validate_cookie

        ok, info = validate_cookie(cookie0)
    except Exception as e:
        logging.debug(f"Cookie 检查异常: {e}")
        return
    if ok:
        _COOKIE_CHECK_STATE["last_fail_key"] = ""
        return
    import time

    fail_key = (info or {}).get("message") or "invalid"
    now = time.time()
    # 同一失败原因 6 小时内不重复推
    if (
        _COOKIE_CHECK_STATE.get("last_fail_key") == fail_key
        and now - _COOKIE_CHECK_STATE.get("last_notify_ts", 0) < 6 * 3600
    ):
        return
    _COOKIE_CHECK_STATE["last_fail_key"] = fail_key
    _COOKIE_CHECK_STATE["last_notify_ts"] = now
    try:
        from quark_auto_save import format_notify, notify_title

        title = notify_title("Cookie")
        body = format_notify(
            "Cookie 失效",
            {"原因": fail_key},
            tip="请到系统配置 → Cookie → 扫码获取后保存",
        )
    except Exception:
        title = "夸克转存 · Cookie"
        body = (
            f"Cookie 失效\n· 原因：{fail_key}\n"
            f"提示：请到系统配置 → Cookie → 扫码获取后保存"
        )
    _send_push_notify(title, body)


def _ensure_background_jobs():
    """注册/刷新后台任务：下载完成通知、Cookie 检查."""
    if scheduler.state == 0:
        scheduler.start()

    def _set_interval(job_id, func, seconds, enabled):
        try:
            if scheduler.get_job(job_id):
                scheduler.remove_job(job_id)
        except Exception:
            pass
        if not enabled:
            return
        scheduler.add_job(
            func,
            "interval",
            seconds=seconds,
            id=job_id,
            max_instances=1,
            coalesce=True,
            replace_existing=True,
        )

    need_dl = _push_flag("ARIA2_DOWNLOAD_COMPLETE_NOTIFY", True) or _push_flag(
        "ARIA2_COMPLETE_REFRESH_MEDIA", True
    )
    _set_interval("aria2_complete_notify", poll_aria2_complete_notify, 30, need_dl)
    if need_dl:
        logging.info(">>> 已启用 Aria2 完成下载轮询（30s）")
    _set_interval(
        "cookie_expire_notify",
        poll_cookie_expire_notify,
        3600,
        _push_flag("COOKIE_EXPIRE_NOTIFY", True),
    )
    if _push_flag("COOKIE_EXPIRE_NOTIFY", True):
        logging.info(">>> 已启用 Cookie 失效检查（1h）")


def _ensure_aria2_complete_job():
    """兼容旧调用名."""
    _ensure_background_jobs()


# 重新加载任务
def reload_tasks():
    # 读取定时规则
    if crontab := config_data.get("crontab"):
        if scheduler.state == 1:
            scheduler.pause()  # 暂停调度器
        trigger = CronTrigger.from_crontab(crontab)
        # 保留后台轮询任务，只清脚本定时
        keep_ids = {"aria2_complete_notify", "cookie_expire_notify"}
        for job in list(scheduler.get_jobs()):
            if job.id not in keep_ids:
                scheduler.remove_job(job.id)
        scheduler.add_job(
            run_python,
            trigger=trigger,
            args=[f"{SCRIPT_PATH} {CONFIG_PATH}"],
            id=SCRIPT_PATH,
            max_instances=1,  # 最多允许1个实例运行
            coalesce=True,  # 合并错过的任务，避免堆积
            misfire_grace_time=300,  # 错过任务的宽限期(秒)，超过则跳过
            replace_existing=True,  # 替换已存在的同ID任务
        )
        if scheduler.state == 0:
            scheduler.start()
        elif scheduler.state == 2:
            scheduler.resume()
        scheduler_state_map = {0: "停止", 1: "运行", 2: "暂停"}
        logging.info(">>> 重载调度器")
        logging.info(f"调度状态: {scheduler_state_map[scheduler.state]}")
        logging.info(f"定时规则: {crontab}")
        logging.info(f"现有任务: {scheduler.get_jobs()}")
        _ensure_background_jobs()
        return True
    else:
        logging.info(">>> no crontab")
        if scheduler.state == 0:
            scheduler.start()
        _ensure_background_jobs()
        return False


def init():
    global config_data, task_plugins_config_default
    logging.info(">>> 初始化配置")
    os.environ.setdefault("CONFIG_PATH", CONFIG_PATH)
    os.environ.setdefault(
        "ARIA2_PENDING_FILE",
        os.path.join(os.path.dirname(os.path.abspath(CONFIG_PATH)), "aria2_pending.json"),
    )
    # 检查配置文件是否存在
    if not os.path.exists(CONFIG_PATH):
        if not os.path.exists(os.path.dirname(CONFIG_PATH)):
            os.makedirs(os.path.dirname(CONFIG_PATH))
        with open("quark_config.json", "rb") as src, open(CONFIG_PATH, "wb") as dest:
            dest.write(src.read())

    # 读取配置
    config_data = Config.read_json(CONFIG_PATH)
    Config.breaking_change_update(config_data)
    if not config_data.get("magic_regex"):
        config_data["magic_regex"] = MagicRename().magic_regex

    # 默认管理账号
    config_data["webui"] = {
        "username": os.environ.get("WEBUI_USERNAME")
        or config_data.get("webui", {}).get("username", "admin"),
        "password": os.environ.get("WEBUI_PASSWORD")
        or config_data.get("webui", {}).get("password", "admin123"),
    }

    # 默认定时规则
    if not config_data.get("crontab"):
        config_data["crontab"] = "0 8,18,20 * * *"

    # 初始化插件配置
    _, plugins_config_default, task_plugins_config_default = Config.load_plugins()
    for name, config in plugins_config_default.items():
        for key, value in config.items():
            config[key] = (
                config_data.setdefault("plugins", {})
                .setdefault(name, {})
                .get(key, value)
            )
    config_data["plugins"] = plugins_config_default

    # 更新配置
    Config.write_json(CONFIG_PATH, config_data)


if __name__ == "__main__":
    init()
    reload_tasks()
    logging.info(">>> 启动Web服务")
    logging.info(f"运行在: http://{HOST}:{PORT}")
    app.run(
        debug=DEBUG,
        host=HOST,
        port=PORT,
    )
