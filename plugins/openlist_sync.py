# plugins: 调用 OpenList 实现跨网盘转存
# author: https://github.com/jenfonro

import re
import json
import requests


def _notify_enabled(flag_name, default=True):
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


def _fmt(headline, fields=None, items=None, tip=None):
    try:
        from quark_auto_save import format_notify

        return format_notify(headline, fields, items, tip)
    except Exception:
        return headline


def _title(kind):
    try:
        from quark_auto_save import notify_title

        return notify_title(kind)
    except Exception:
        return f"夸克转存 · {kind}"


def _notify_now(title, body):
    """失败立刻推；成功走批量队列。"""
    try:
        from quark_auto_save import notify_now, add_notify

        if _notify_enabled("OPENLIST_SYNC_NOTIFY", True):
            notify_now(title, body, flag="OPENLIST_SYNC_NOTIFY", default=True)
        else:
            add_notify(body)
    except Exception:
        print("📢", body)


def _fail(taskname, msg, dest=""):
    _notify_now(
        _title("同步失败"),
        _fmt(
            "跨盘同步失败",
            {"任务": taskname, "原因": msg, "目标": dest},
        ),
    )


class Openlist_sync:

    default_config = {
        "tips_openlist_sync": (
            "作用：夸克转存完成后，经 OpenList 复制到另一网盘（如 115）。"
            "rapid_only 默认开启：源文件无目标盘所需哈希（如 115 要 SHA1）则跳过，避免下传；"
            "有哈希才提交复制（OpenList 优先秒传）。"
            "前置：OpenList 已挂载「夸克」和「目标盘」；夸克建议用 Quark Open 驱动以便带出 SHA1。"
            "任务里 addition.openlist_sync.enable 需设为 true。"
        ),
        "url": "",  # OpenList服务器URL
        "token": "",  # OpenList服务器Token
        "quark_storage_id": "",  # OpenList 服务器夸克存储 ID
        "save_storage_id": "",  # OpenList 服务器同步的存储 ID
        "tv_mode": "",  # TV库模式，填入非0值开启
        "rapid_only": True,  # 仅秒传：无可用哈希则跳过，不走下传
    }
    is_active = False
    # 缓存参数

    default_task_config = {
        "enable": False,  # 当前任务开关
        "save_path": "",  # 留空=跟夸克任务保存路径一致
        "verify_path": "",  # 去重对照目录，多源合并时用；留空=同 save_path
        "full_path_mode": False,  # true 时 save_path 填 OpenList 完整路径
    }

    def __init__(self, **kwargs):
        self.plugin_name = self.__class__.__name__.lower()
        if kwargs:
            for key, _ in self.default_config.items():
                if key in kwargs:
                    setattr(self, key, kwargs[key])
                else:
                    print(f"{self.__class__.__name__} 模块缺少必要参数: {key}")
            if self.url and self.token:
                if self.verify_server():
                    self.is_active = True

    def _send_request(self, method, url, **kwargs):
        headers = {"Authorization": self.token, "Content-Type": "application/json"}
        if "headers" in kwargs:
            headers = kwargs["headers"]
            del kwargs["headers"]
        try:
            response = requests.request(method, url, headers=headers, **kwargs)
            # print(f"{response.text}")
            # response.raise_for_status()  # 检查请求是否成功，但返回非200也会抛出异常
            return response
        except Exception as e:
            print(f"_send_request error:\n{e}")
            fake_response = requests.Response()
            fake_response.status_code = 500
            fake_response._content = b'{"status": 500, "message": "request error"}'
            return fake_response

    def verify_server(self):
        url = f"{self.url}/api/me"
        querystring = ""
        headers = {"Authorization": self.token, "Content-Type": "application/json"}
        try:
            response = requests.request("GET", url, headers=headers, params=querystring)
            response.raise_for_status()
            response = response.json()
            if response.get("code") == 200:
                if response.get("data").get("username") == "guest":
                    print(f"OpenList登陆失败，请检查token")
                else:
                    print(
                        f"OpenList登陆成功，当前用户: {response.get('data').get('username')}"
                    )
                    return True
            else:
                print(f"OpenList同步: 连接服务器失败❌ {response.get('message')}")
        except requests.exceptions.RequestException as e:
            print(f"获取OpenList信息出错: {e}")
        return False

    def run(self, task, **kwargs):
        task_cfg = task.get("addition", {}).get(
            self.plugin_name, self.default_task_config
        )
        if not task_cfg.get("enable"):
            return 0
        taskname = task.get("taskname", "")
        print(f"开始进行 OpenList 同步")

        # 获取夸克挂载根目录
        data = self.get_storage_path(self.quark_storage_id)
        if not isinstance(data, dict) or not data.get("driver"):
            msg = f"无法获取夸克存储 {self.quark_storage_id}"
            print(f"OpenList同步: {msg}")
            _fail(taskname, msg)
            return 0
        self.quark_driver = data.get("driver") or ""
        if not self._is_quark_driver(self.quark_driver):
            msg = f"存储 {self.quark_storage_id} 不是夸克驱动（{self.quark_driver}）"
            print(f"OpenList同步: {msg}")
            _fail(taskname, msg)
            return 0
        addition_raw = data.get("addition") or ""
        if isinstance(addition_raw, dict):
            quark_mount_root_path = str(addition_raw.get("root_folder_id", ""))
        else:
            quark_mount_root_path = re.sub(
                r".*root_folder_id\":\"", "", str(addition_raw)
            )
            quark_mount_root_path = re.sub(r"\",.*", "", quark_mount_root_path)
        if quark_mount_root_path not in ("0", ""):
            msg = f"夸克存储 {self.quark_storage_id} 未挂载根目录"
            print(f"OpenList同步: {msg}")
            _fail(taskname, msg)
            return 0
        self.quark_mount_path = data.get("mount_path") or ""

        # 获取保存路径的挂载根目录
        if str(self.save_storage_id) not in ("", "0"):
            data = self.get_storage_path(self.save_storage_id)
            if not isinstance(data, dict) or not data.get("mount_path"):
                msg = f"无法获取目标存储 {self.save_storage_id}"
                print(f"OpenList同步: {msg}")
                _fail(taskname, msg)
                return 0
            self.save_mount_path = data["mount_path"]
            self.save_driver = data.get("driver") or ""
        else:
            self.save_mount_path = ""
            self.save_driver = ""

        # 保存 / 校验 / 源路径
        if not task_cfg.get("save_path"):
            self.save_path = self._join_path(self.save_mount_path, task.get("savepath"))
        elif task_cfg.get("full_path_mode"):
            self.save_path = self._join_path(task_cfg.get("save_path"))
        else:
            self.save_path = self._join_path(
                self.save_mount_path, task_cfg.get("save_path")
            )
        if task_cfg.get("verify_path"):
            if task_cfg.get("full_path_mode"):
                self.verify_path = self._join_path(task_cfg.get("verify_path"))
            else:
                self.verify_path = self._join_path(
                    self.save_mount_path, task_cfg.get("verify_path")
                )
        else:
            self.verify_path = self.save_path
        self.source_path = self._join_path(
            self.quark_mount_path, task.get("savepath")
        )
        self.taskname = f"{task['taskname']}"
        dir_exists = bool(self.get_path(self.save_path))

        # 获取网盘已有文件
        source_dir_list = self.get_path_list(self.source_path)
        if not source_dir_list:
            msg = "获取夸克文件列表失败，请刷新 OpenList 夸克目录"
            print(msg)
            _fail(taskname, msg)
            return 0
        self.tv_mode = not (
            self.tv_mode == 0 or self.tv_mode == "" or self.tv_mode is False
        )

        if not dir_exists:
            self.get_save_file([], source_dir_list)
        else:
            verify_dir_list = self.get_path_list(self.verify_path) or []
            self.get_save_file(verify_dir_list, source_dir_list)

        dest_label = self.save_driver or "目标盘"
        skipped_no_hash = []
        rapid = self._rapid_only_enabled()
        if self.save_file_data and rapid:
            # 源列表完全无哈希时早停，避免对每个文件打 fs/get
            if not self._source_has_any_hash(source_dir_list, self.save_file_data):
                print(
                    f"仅秒传：源 [{self.quark_driver}] 列表无可用哈希，"
                    f"疑似非 Quark Open，全部跳过（{len(self.save_file_data)}）"
                )
                skipped_no_hash = list(self.save_file_data)
                self.save_file_data = []
            else:
                self.save_file_data, skipped_no_hash = self.filter_rapid_only(
                    self.save_file_data, source_dir_list
                )
            if skipped_no_hash:
                print(
                    f"仅秒传：跳过 {len(skipped_no_hash)} 个（无目标盘所需哈希/目录）"
                )
                for n in skipped_no_hash[:20]:
                    print(f"└── ⏭️{n}")

        if self.save_file_data:
            ok, err = self.save_start(self.save_file_data)
            print("同步的文件列表：")
            for save_file in self.save_file_data:
                print(f"└── 🎞️{save_file}")
            names = self.save_file_data
            mode = "仅秒传" if rapid else "同步"
            if ok:
                body = _fmt(
                    f"跨盘同步已提交（{mode}）",
                    {
                        "任务": taskname,
                        "目标盘": dest_label,
                        "路径": self.save_path,
                        "复制": f"{len(names)} 个",
                        "跳过": (
                            f"{len(skipped_no_hash)} 个（无哈希）"
                            if skipped_no_hash
                            else ""
                        ),
                    },
                    items=names,
                )
                if _notify_enabled("OPENLIST_SYNC_NOTIFY", True):
                    _add_notify(body)
                else:
                    print("📢", body)
            else:
                _fail(taskname, err or "OpenList 复制失败", self.save_path)
        elif skipped_no_hash:
            body = _fmt(
                "跨盘同步已跳过（仅秒传）",
                {
                    "任务": taskname,
                    "目标盘": dest_label,
                    "跳过": f"{len(skipped_no_hash)} 个",
                },
                tip="请改用 Quark Open 驱动并刷新目录以提供 SHA1",
            )
            print(body)
            if _notify_enabled("OPENLIST_SYNC_NOTIFY", True):
                _add_notify(body)
        else:
            print("没有需要同步的文件")

    def _rapid_only_enabled(self):
        val = getattr(self, "rapid_only", True)
        if isinstance(val, bool):
            return val
        return str(val).lower() not in ("false", "0", "no", "off", "")

    @staticmethod
    def _norm_driver(driver):
        return re.sub(r"[\s_\-]+", "", (driver or "").lower())

    @classmethod
    def _is_quark_driver(cls, driver):
        d = cls._norm_driver(driver)
        # Quark / QuarkOpen；排除 QuarkTV
        return d.startswith("quark") and "tv" not in d

    @staticmethod
    def _join_path(*parts):
        segs = []
        for p in parts:
            if p is None:
                continue
            s = str(p).replace("\\", "/").strip("/")
            if s:
                segs.append(s)
        return "/" + "/".join(segs) if segs else "/"

    @staticmethod
    def _parse_hash_info(item):
        if not isinstance(item, dict):
            return {}
        hi = item.get("hash_info")
        if isinstance(hi, dict):
            return {str(k).lower(): v for k, v in hi.items() if v}
        raw = item.get("hashinfo")
        if isinstance(raw, str) and raw.strip() and raw.strip().lower() != "null":
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    return {str(k).lower(): v for k, v in data.items() if v}
            except Exception:
                pass
        return {}

    @classmethod
    def _dest_hash_requirement(cls, driver):
        """返回 (所需哈希列表, 是否必须全部具备)。未知驱动 → None 表示无法秒传。"""
        d = cls._norm_driver(driver)
        if "115" in d:
            return ["sha1"], False
        if "aliyun" in d or "alipan" in d:
            return ["sha1"], False
        if "123" in d:
            return ["md5", "sha1"], False
        if any(x in d for x in ("pikpak", "thunder", "xunlei", "febbox")):
            return ["gcid"], False
        if "189" in d:
            # 完整秒传还需分片 MD5，列表通常没有 → 仅秒传模式下跳过
            return None, False
        if d.startswith("quark") or d == "uc":
            return ["md5", "sha1"], True
        return None, False

    @staticmethod
    def _hash_ok(hash_info, needed, require_all):
        if not needed:
            return False
        if require_all:
            return all(hash_info.get(k) for k in needed)
        return any(hash_info.get(k) for k in needed)

    def _source_has_any_hash(self, source_dir_list, names):
        """列表或探测一次 fs/get，判断源是否能提供哈希。"""
        needed, require_all = self._dest_hash_requirement(self.save_driver)
        if needed is None:
            return False
        by_name = {x.get("name"): x for x in (source_dir_list or []) if x.get("name")}
        probe_name = None
        for name in names:
            item = by_name.get(name) or {}
            if item.get("is_dir"):
                continue
            if self._hash_ok(self._parse_hash_info(item), needed, require_all):
                return True
            if probe_name is None:
                probe_name = name
        if not probe_name:
            return False
        detail = self.get_file_info(self._join_path(self.source_path, probe_name))
        return self._hash_ok(self._parse_hash_info(detail or {}), needed, require_all)

    def get_file_info(self, path):
        url = f"{self.url}/api/fs/get"
        payload = json.dumps(
            {"path": path, "password": "", "page": 1, "per_page": 0, "refresh": False}
        )
        response = self._send_request("POST", url, data=payload)
        if response.status_code != 200:
            return None
        try:
            data = response.json()
        except Exception:
            return None
        if data.get("code") != 200:
            return None
        return data.get("data") or {}

    def filter_rapid_only(self, names, source_dir_list, max_get=20):
        """只保留具备目标盘秒传所需哈希的文件；目录与无哈希文件跳过。"""
        by_name = {x.get("name"): x for x in (source_dir_list or []) if x.get("name")}
        needed, require_all = self._dest_hash_requirement(self.save_driver)
        if needed is None:
            print(
                f"仅秒传：目标驱动 [{self.save_driver}] 无法可靠秒传，全部跳过"
            )
            return [], list(names)

        keep, skip = [], []
        get_used = 0
        for name in names:
            item = by_name.get(name) or {}
            if item.get("is_dir"):
                skip.append(f"{name}(目录)")
                continue
            hi = self._parse_hash_info(item)
            if not self._hash_ok(hi, needed, require_all) and get_used < max_get:
                detail = self.get_file_info(self._join_path(self.source_path, name))
                get_used += 1
                hi = self._parse_hash_info(detail or {})
            if self._hash_ok(hi, needed, require_all):
                keep.append(name)
            else:
                skip.append(name)
        if get_used:
            print(f"仅秒传：补充查询哈希 {get_used} 次")
        return keep, skip

    def save_start(self, save_file_data):
        url = f"{self.url}/api/fs/copy"
        payload = json.dumps(
            {
                "src_dir": self.source_path,
                "dst_dir": self.save_path,
                "names": save_file_data,
            }
        )
        response = self._send_request("POST", url, data=payload)
        try:
            self.copy_task = response.json()
        except Exception:
            self.copy_task = {}
        if response.status_code != 200:
            print("未能进行OpenList同步，请手动同步")
            return False, f"HTTP {response.status_code}"
        code = (self.copy_task or {}).get("code")
        if code not in (None, 200):
            err = (self.copy_task or {}).get("message") or f"code={code}"
            print(f"OpenList创建任务失败: {err}")
            return False, err
        print("OpenList创建任务成功")
        return True, None

    def get_save_file(self, target_dir_list, source_dir_list):
        self.save_file_data = []
        if target_dir_list == []:
            for source_list in source_dir_list:
                if self.tv_mode:
                    if re.search(
                        self.taskname + r"\.s\d{1,3}e\d{1,3}\.(mkv|mp4)",
                        source_list["name"],
                        re.IGNORECASE,
                    ):
                        self.save_file_data.append(source_list["name"])
                else:
                    self.save_file_data.append(source_list["name"])
        else:
            for source_list in source_dir_list:
                skip = False
                source_list_filename = (
                    source_list["name"]
                    .replace(".mp4", "")
                    .replace(".mkv", "")
                    .replace(self.taskname + ".", "")
                    .lower()
                )
                for target_list in target_dir_list:
                    if source_list["is_dir"]:
                        # print(f"跳过目录同步")
                        skip = True
                        break
                    if self.tv_mode:
                        target_list_filename = (
                            target_list["name"]
                            .replace(".mp4", "")
                            .replace(".mkv", "")
                            .replace(self.taskname + ".", "")
                            .lower()
                        )
                        if source_list_filename == target_list_filename:
                            # print(f"文件存在，名称为：{target_list['name']}")
                            skip = True
                            break
                    else:
                        if source_list["name"] == target_list["name"]:
                            # print(f"文件存在，名称为：{target_dir['name']}")
                            skip = True
                            break
                    if self.tv_mode:
                        if re.search(
                            self.taskname + r"\.s\d{1,3}e\d{1,3}\.(mkv|mp4)",
                            source_list["name"],
                            re.IGNORECASE,
                        ):
                            # 添加一句验证，如果有MKV，MP4存在时，则只保存某一个格式
                            if re.search(
                                self.taskname + r"\.s\d{1,3}e\d{1,3}\.mp4",
                                source_list["name"],
                                re.IGNORECASE,
                            ):
                                for all_file in source_dir_list:
                                    if (
                                        source_list["name"].replace(".mp4", ".mkv")
                                        == all_file["name"]
                                    ):
                                        print(
                                            f"{source_list['name']}拥有相同版本的MKV文件，跳过复制"
                                        )
                                        skip = True
                if not skip:
                    self.save_file_data.append(source_list["name"])

    def get_path_list(self, path):
        url = f"{self.url}/api/fs/list"
        payload = json.dumps(
            {"path": path, "password": "", "page": 1, "per_page": 0, "refresh": True}
        )
        response = self._send_request("POST", url, data=payload)
        if response.status_code != 200:
            print(f"获取OpenList目录出错: {response}")
            return []
        try:
            data = response.json()
            content = (data.get("data") or {}).get("content")
            return content if isinstance(content, list) else []
        except Exception as e:
            print(f"获取OpenList目录解析失败: {e}")
            return []

    def get_path(self, path):
        url = f"{self.url}/api/fs/list"
        payload = json.dumps({"path": path, "password": "", "force_root": False})
        response = self._send_request("POST", url, data=payload)
        if response.status_code != 200 or response.json()["message"] != "success":
            return False
        else:
            return True

    def get_storage_path(self, storage_id):
        url = f"{self.url}/api/admin/storage/get"
        headers = {"Authorization": self.token}
        querystring = {"id": storage_id}
        try:
            response = requests.request("GET", url, headers=headers, params=querystring)
            response.raise_for_status()
            data = response.json()
            if data.get("code") == 200:
                return data.get("data", [])
            else:
                print(f"OpenList同步: 存储{storage_id}连接失败❌ {data.get('message')}")
        except Exception as e:
            print(f"OpenList同步: 获取OpenList存储出错 {e}")
        return []
