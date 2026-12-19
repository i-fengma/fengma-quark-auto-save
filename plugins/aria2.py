import json
import os
import sys
from datetime import datetime

import requests


def _notify_enabled(flag_name, default=True):
    """读取 push_config 中的开关（兼容 bool / 字符串）."""
    try:
        from quark_auto_save import CONFIG_DATA

        val = CONFIG_DATA.get("push_config", {}).get(flag_name, default)
    except Exception:
        val = default
    if val is None:
        return default
    return str(val).lower() not in ("false", "0", "no", "off", "")


def _add_notify(text):
    try:
        from quark_auto_save import add_notify

        add_notify(text)
    except Exception:
        print("📢", text)


def _pending_file():
    env = os.environ.get("ARIA2_PENDING_FILE")
    if env:
        return env
    if len(sys.argv) > 1 and str(sys.argv[1]).endswith(".json"):
        return os.path.join(
            os.path.dirname(os.path.abspath(sys.argv[1])), "aria2_pending.json"
        )
    config_path = os.environ.get("CONFIG_PATH", "./config/quark_config.json")
    return os.path.join(os.path.dirname(os.path.abspath(config_path)), "aria2_pending.json")


def _load_pending():
    path = _pending_file()
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else data.get("items", [])
    except Exception:
        return []


def _save_pending(items):
    path = _pending_file()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)


def append_pending(entries):
    """追加待完成下载，供 Web 服务轮询完成通知."""
    if not entries:
        return
    items = _load_pending()
    seen = {i.get("gid") for i in items if i.get("gid")}
    for entry in entries:
        gid = entry.get("gid")
        if gid and gid not in seen:
            items.append(entry)
            seen.add(gid)
    _save_pending(items)


class Aria2:

    default_config = {
        "tips_aria2": (
            "作用：转存后把文件推到 Aria2 下载到本地。"
            "host_port 例：172.17.0.1:6800 或 http://127.0.0.1:6800；"
            "secret 与 Aria2 rpc-secret 一致；dir 为 Aria2 容器内可写目录。"
            "任务里 auto_download 默认开启。"
        ),
        "host_port": "172.17.0.1:6800",  # Aria2 RPC地址，填入格式支持：host:port 或 http(s)://host:port
        "secret": "",  # Aria2 RPC 密钥
        "dir": "/Downloads",  # 下载目录，需要Aria2有权限访问
    }
    default_task_config = {
        "auto_download": True,  # 是否自动添加下载任务（默认开启）
        "download_subdir": False,  # 是否递归下载子目录和文件
        "save_path": "",  # 留空时跟随夸克网盘目录结构（dir/夸克路径），填写时下载到 dir/save_path/
        "pause": False,  # 添加任务后为暂停状态，不自动开始（手动下载）
    }
    is_active = False
    rpc_url = None

    _STATUS_KEYS = [
        "gid",
        "status",
        "totalLength",
        "completedLength",
        "downloadSpeed",
        "uploadSpeed",
        "connections",
        "dir",
        "files",
        "bittorrent",
        "errorMessage",
    ]
    _ACTIONS = {
        "pause": "aria2.pause",
        "unpause": "aria2.unpause",
        "remove": "aria2.remove",
        "remove_result": "aria2.removeDownloadResult",
        "removeresult": "aria2.removeDownloadResult",
        "purge": "aria2.removeDownloadResult",
    }

    def __init__(self, quiet=False, **kwargs):
        self.plugin_name = self.__class__.__name__.lower()
        self.quiet = quiet
        self.version = ""
        self.is_active = False
        self.rpc_url = None
        if not kwargs:
            return
        for key in self.default_config:
            if key in kwargs:
                setattr(self, key, kwargs[key])
            else:
                print(f"{self.plugin_name} 模块缺少必要参数: {key}")
        if getattr(self, "host_port", None):
            self.rpc_url = self._get_rpc_url(self.host_port)
            self.is_active = bool(self.get_version())

    def _log(self, msg):
        if not self.quiet:
            print(msg)

    def _get_rpc_url(self, endpoint):
        if "://" in endpoint:
            scheme, url_part = endpoint.split("://", 1)
            host_port, _, path = url_part.partition("/")
            return f"{scheme.lower()}://{host_port}/{path or 'jsonrpc'}"
        return f"http://{endpoint}/jsonrpc"

    def _recursive_dir(self, account, fid, parent_path, file_fids, file_paths):
        self._log(f"Aria2下载: 递归目录 {parent_path}")
        for item in account.ls_dir(fid)["data"]["list"]:
            item_path = (
                f"{parent_path}/{item['file_name']}"
                if parent_path
                else item["file_name"]
            )
            if item["dir"]:
                self._recursive_dir(
                    account, item["fid"], item_path, file_fids, file_paths
                )
            else:
                file_fids.append(item["fid"])
                file_paths.append(item_path)

    def run(self, task, **kwargs):
        task_config = task.get("addition", {}).get(
            self.plugin_name, self.default_task_config
        )
        if not task_config.get("auto_download"):
            return
        tree = kwargs.get("tree")
        account = kwargs.get("account")
        if not (tree and account):
            return

        nodes = sorted(
            tree.all_nodes_itr(), key=lambda node: node.data.get("path", "")
        )
        file_fids, file_paths = [], []
        for node in nodes:
            if not node.data.get("is_dir", True):
                file_fids.append(node.data.get("fid"))
                file_paths.append(node.data.get("path"))
            elif not node.is_root() and task_config.get("download_subdir"):
                self._recursive_dir(
                    account,
                    node.data.get("fid"),
                    node.data.get("path"),
                    file_fids,
                    file_paths,
                )
        if not file_fids:
            self._log("Aria2下载: 没有下载任务，跳过")
            return

        download_return, cookie = account.download(file_fids)
        file_urls = [item["download_url"] for item in download_return["data"]]
        pause = str(task_config.get("pause")).lower()
        custom_save = (task_config.get("save_path") or "").strip("/")
        headers = [
            f"Cookie: {cookie or account.cookie}",
            f"User-Agent: {account.USER_AGENT}",
        ]

        added = []
        for file_url, file_path in zip(file_urls, file_paths):
            self._log(f"📥 Aria2下载: {file_path}")
            if custom_save:
                local_path = f"{self.dir}/{custom_save}/{os.path.basename(file_path)}"
            else:
                local_path = f"{self.dir}{file_path}"
            gid = self.add_uri(
                [
                    [file_url],
                    {
                        "header": headers,
                        "out": os.path.basename(local_path),
                        "dir": os.path.dirname(local_path),
                        "pause": pause,
                    },
                ]
            )
            if gid:
                added.append(
                    {
                        "gid": gid,
                        "name": os.path.basename(local_path),
                        "path": file_path,
                        "taskname": task.get("taskname") or "",
                        "savepath": task.get("savepath") or "",
                        "added_at": datetime.now().isoformat(timespec="seconds"),
                    }
                )

        if not added:
            return

        # 开启下载任务通知
        if _notify_enabled("ARIA2_DOWNLOAD_START_NOTIFY", True):
            try:
                from quark_auto_save import format_notify

                body = format_notify(
                    "开始下载",
                    {
                        "任务": task.get("taskname") or "任务",
                        "数量": f"{len(added)} 个",
                    },
                    items=[item["name"] for item in added],
                    max_items=15,
                )
            except Exception:
                body = (
                    f"开始下载\n· 任务：{task.get('taskname') or '任务'}\n"
                    + "\n".join(f"  - {item['name']}" for item in added[:15])
                )
            _add_notify(body)

        # 记录待完成项：完成通知 或 刷新媒体库 任一开启都需要轮询
        if _notify_enabled("ARIA2_DOWNLOAD_COMPLETE_NOTIFY", True) or _notify_enabled(
            "ARIA2_COMPLETE_REFRESH_MEDIA", True
        ):
            append_pending(added)

    def _make_rpc_request(self, method, params=None):
        rpc_params = list(params or [])
        if self.secret:
            rpc_params.insert(0, f"token:{self.secret}")
        try:
            response = requests.post(
                self.rpc_url,
                json={
                    "jsonrpc": "2.0",
                    "id": "quark-auto-save",
                    "method": method,
                    "params": rpc_params,
                },
                timeout=10,
                verify=False,
            )
            response.raise_for_status()
            return response.json()
        except Exception as e:
            self._log(f"Aria2下载: 错误{e}")
        return {}

    def _rpc_result(self, method, params=None, default=None):
        response = self._make_rpc_request(method, params)
        if not response:
            return default
        return response.get("result", default)

    def get_version(self):
        result = self._rpc_result("aria2.getVersion")
        if result:
            self.version = result.get("version", "")
            self._log(f"Aria2下载: v{self.version}")
            return True
        self._log("Aria2下载: 连接失败")
        return False

    def add_uri(self, params=None):
        return self._rpc_result("aria2.addUri", params, default=None)

    def tell_status(self, gid, keys=None):
        return self._rpc_result(
            "aria2.tellStatus", [gid, keys or self._STATUS_KEYS], default=None
        )

    def tell_active(self, keys=None):
        return self._rpc_result(
            "aria2.tellActive", [keys or self._STATUS_KEYS], default=[]
        )

    def tell_waiting(self, offset=0, num=100, keys=None):
        return self._rpc_result(
            "aria2.tellWaiting",
            [offset, num, keys or self._STATUS_KEYS],
            default=[],
        )

    def tell_stopped(self, offset=0, num=100, keys=None):
        return self._rpc_result(
            "aria2.tellStopped",
            [offset, num, keys or self._STATUS_KEYS],
            default=[],
        )

    def get_global_stat(self):
        return self._rpc_result("aria2.getGlobalStat", default={})

    def do_action(self, action, gid=None):
        action = (action or "").lower()
        if action in ("pauseall", "pause_all"):
            result = self._rpc_result("aria2.pauseAll")
            return (result, None) if result is not None else (None, "全暂停失败")
        if action in ("unpauseall", "unpause_all", "resumeall"):
            result = self._rpc_result("aria2.unpauseAll")
            return (result, None) if result is not None else (None, "全续传失败")
        if action == "retry":
            if not gid:
                return None, "缺少 gid"
            return self.retry_download(gid)
        method = self._ACTIONS.get(action)
        if not method or not gid:
            return None, f"未知操作或不支持: {action}"
        result = self._rpc_result(method, [gid])
        return (result, None) if result is not None else (None, f"{action} 失败")

    def retry_download(self, gid):
        """失败任务重试：取出 URI/目录后重新 addUri."""
        info = self.tell_status(
            gid,
            [
                "gid",
                "status",
                "dir",
                "files",
                "errorMessage",
            ],
        )
        if not info:
            return None, "无法获取任务状态"
        status = (info.get("status") or "").lower()
        if status not in ("error", "complete", "removed"):
            return None, f"当前状态 {status or '?'} 不可重试（仅 error/complete）"
        files = info.get("files") or []
        uris = []
        out_name = ""
        for f in files:
            for u in f.get("uris") or []:
                uri = u.get("uri") if isinstance(u, dict) else None
                if uri and uri not in uris:
                    uris.append(uri)
            if not out_name:
                path = f.get("path") or ""
                out_name = os.path.basename(path) if path else ""
        if not uris:
            return None, "任务无可用下载地址，无法重试"
        # 清理旧记录（error/complete 在 stopped 列表）
        self._rpc_result("aria2.removeDownloadResult", [gid])
        options = {"dir": info.get("dir") or self.dir}
        if out_name:
            options["out"] = out_name
        new_gid = self.add_uri([uris, options])
        if not new_gid:
            return None, "重新添加下载失败"
        # 纳入完成轮询（通知 / 刷新媒体库）
        if _notify_enabled("ARIA2_DOWNLOAD_COMPLETE_NOTIFY", True) or _notify_enabled(
            "ARIA2_COMPLETE_REFRESH_MEDIA", True
        ):
            append_pending(
                [
                    {
                        "gid": new_gid,
                        "name": out_name or new_gid,
                        "path": out_name or "",
                        "taskname": "",
                        "savepath": "",
                        "added_at": datetime.now().isoformat(timespec="seconds"),
                    }
                ]
            )
        return new_gid, None

    def get_downloads(self):
        return {
            "active": self.tell_active() or [],
            "waiting": self.tell_waiting() or [],
            "stopped": self.tell_stopped() or [],
            "stat": self.get_global_stat() or {},
            "version": self.version
            or (self._rpc_result("aria2.getVersion") or {}).get("version", ""),
        }
