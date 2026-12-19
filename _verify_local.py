# -*- coding: utf-8 -*-
"""本地自检：迁移、插件加载、MagicRename、关键回归点。"""
import copy
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from quark_auto_save import (
    Config,
    MagicRename,
    notify_task_invalid,
    notify_task_recovered,
)
import quark_auto_save as qas


def test_migration():
    cfg = {
        "plugins": {
            "alist": {"url": "http://x:5244", "token": "t", "storage_id": "1"},
            "alist_strm_gen": {
                "url": "http://x",
                "token": "t",
                "storage_id": "1",
                "tips_alist_refresh": "old",
            },
            "aria2": {"host_port": "1.2.3.4:6800"},
        },
        "tasklist": [
            {
                "replace": "$TASKNAME",
                "addition": {
                    "alist_sync": {"enable": True, "save_path": "/a"},
                    "aria2": {},
                },
            }
        ],
        "push_config": {},
    }
    Config.breaking_change_update(cfg)
    assert "alist" not in cfg["plugins"], list(cfg["plugins"])
    assert cfg["plugins"]["openlist"]["url"] == "http://x:5244"
    assert "tips_openlist_refresh" in cfg["plugins"]["openlist_strm_gen"]
    assert "tips_alist_refresh" not in cfg["plugins"]["openlist_strm_gen"]
    assert "alist_sync" not in cfg["tasklist"][0]["addition"]
    assert cfg["tasklist"][0]["addition"]["openlist_sync"]["enable"] is True
    assert cfg["tasklist"][0]["addition"]["aria2"]["auto_download"] is True
    assert "{TASKNAME}" in cfg["tasklist"][0]["replace"]
    assert cfg["push_config"].get("TASK_INVALID_NOTIFY") is True
    print("OK migration")


def test_notify_task_invalid_dedupe():
    sent = []

    def _fake_send(title, body):
        sent.append((title, body))

    qas.CONFIG_DATA = {"push_config": {"TASK_INVALID_NOTIFY": True}}
    qas.send_ql_notify = _fake_send
    task = {"taskname": "监视A"}
    notify_task_invalid(task, "分享已失效")
    assert task["shareurl_ban"] == "分享已失效"
    assert len(sent) == 1
    assert sent[0][0] == "夸克转存 · 失效"
    assert "· 任务：监视A" in sent[0][1]
    assert "· 原因：分享已失效" in sent[0][1]
    notify_task_invalid(task, "分享已失效")  # 同原因不重复
    assert len(sent) == 1
    notify_task_invalid(task, "分享为空，文件已被分享者删除")
    assert len(sent) == 2
    task.pop("shareurl_ban", None)
    notify_task_recovered(task)
    assert len(sent) == 3
    assert sent[2][0] == "夸克转存 · 恢复"
    from quark_auto_save import format_notify

    sample = format_notify("追更成功", {"任务": "A"}, items=["a.mkv", "b.mkv"])
    assert "文件（2）" in sample and "  - a.mkv" in sample
    # MagicRename 实例不污染类默认
    a = MagicRename({"$TV_PREFIX": {"pattern": "x", "replace": "y"}})
    b = MagicRename()
    assert b.magic_regex["$TV_PREFIX"]["pattern"] != "x"
    assert a.magic_regex["$TV_PREFIX"]["pattern"] == "x"
    print("OK task invalid notify")


def test_load_plugins():
    plugins_cfg = {
        "openlist": {"url": "", "token": "", "storage_id": ""},
        "aria2": {"host_port": "", "secret": "", "dir": "/Downloads"},
    }
    _, pconf, tconf = Config.load_plugins(copy.deepcopy(plugins_cfg))
    assert "openlist" in pconf
    assert "openlist_sync" in tconf
    assert "alist" not in pconf
    for name in ("openlist", "openlist_strm", "openlist_strm_gen", "openlist_sync"):
        assert name in pconf, name
    print("OK load_plugins", len(pconf), "plugins")


def test_legacy_plugin_flags():
    os.environ["PLUGIN_FLAGS"] = "-alist,-alist_sync"
    try:
        # 清掉已 import 的插件模块缓存，避免干扰
        for key in list(sys.modules):
            if key.startswith("plugins.openlist") or key.startswith("plugins.alist"):
                del sys.modules[key]
        _, pconf, _ = Config.load_plugins({})
        assert "openlist" not in pconf, list(pconf)
        assert "openlist_sync" not in pconf
        assert "aria2" in pconf
        print("OK legacy PLUGIN_FLAGS")
    finally:
        os.environ.pop("PLUGIN_FLAGS", None)


def test_magic_rename_ee():
    import re

    mr = MagicRename()
    mr.set_taskname("Demo")
    pattern, replace = mr.magic_regex_conv("$TV_PREFIX", "")
    out = mr.sub(pattern, replace, "Show.E01.mkv")
    assert out.startswith("S01E01"), out
    assert "Show.E01" in out, out
    # 01_xxx 开头集数
    out_num = mr.sub(pattern, replace, "01_4K国粤双语.mkv")
    assert out_num.startswith("S01E01 - 01_"), out_num
    out_num2 = mr.sub(pattern, replace, "03_4K国语.mp4")
    assert out_num2.startswith("S01E03 - 03_"), out_num2
    # 综艺第N期（忽略沉浸版等杂质）
    out_show = mr.sub(pattern, replace, "2026.10.22_沉浸版第2期_4K.mp4")
    assert out_show.startswith("S01E02 - "), out_show
    # {E} 不得吞掉 {EE}
    out2 = mr.sub(r"^(.*)$", r"{EE}-{E}-\1", "fooE12.mp4")
    assert out2.startswith("12-12-") or "12" in out2[:8], out2

    # 电影去预告
    mp, mrpl = mr.magic_regex_conv("$MOVIE", "")
    assert re.search(mp, "流浪地球.mkv")
    assert not re.search(mp, "流浪地球-预告.mkv")
    assert not re.search(mp, "movie.Trailer.mp4")

    # 综艺：只加前缀，按顺序自动 +1
    sp, sr = mr.magic_regex_conv("$SHOW_PREFIX", "")
    assert "S01E{II}" in sr, sr
    assert re.search(sp, "节目第1期_4K.mp4")
    files = [
        {
            "file_name": n,
            "file_name_re": mr.sub(sp, sr, n),
            "dir": False,
            "updated_at": i,
        }
        for i, n in enumerate(
            [
                "2026.10.22_沉浸版第1期_4K.mp4",
                "2026.10.23_加更版第1期_4K.mp4",
                "2026.10.29_第3期（上）_4K.mp4",
            ],
            1,
        )
    ]
    mr.sort_file_list(files)
    assert files[0]["file_name_re"].startswith("S01E01 - "), files[0]
    assert files[1]["file_name_re"].startswith("S01E02 - "), files[1]
    assert files[2]["file_name_re"].startswith("S01E03 - "), files[2]
    assert "加更版第1期" in files[1]["file_name_re"]

    # 动画过滤 OP
    ap, ar = mr.magic_regex_conv("$ANIME_PREFIX", "")
    assert re.search(ap, "01_本篇.mkv")
    assert not re.search(ap, "OP1.mkv")
    assert mr.sub(ap, ar, "02_本篇.mkv").startswith("S01E02 - ")

    print("OK MagicRename {EE}", out, out_num, out_show)


def test_openlist_sync_rapid_only():
    from plugins.openlist_sync import Openlist_sync

    needed, require_all = Openlist_sync._dest_hash_requirement("115 Open")
    assert needed == ["sha1"] and require_all is False
    hi = {"sha1": "ABC"}
    assert Openlist_sync._hash_ok(hi, needed, require_all)
    assert not Openlist_sync._hash_ok({}, needed, require_all)
    assert Openlist_sync._parse_hash_info({"hash_info": {"sha1": "x"}})["sha1"] == "x"
    assert Openlist_sync._dest_hash_requirement("Local")[0] is None
    assert Openlist_sync._is_quark_driver("Quark")
    assert Openlist_sync._is_quark_driver("QuarkOpen")
    assert not Openlist_sync._is_quark_driver("QuarkTV")
    assert Openlist_sync._join_path("/quark/", "/影视/剧") == "/quark/影视/剧"
    print("OK openlist_sync rapid_only")


def test_aria2_pending_gate():
    src = open("plugins/aria2.py", encoding="utf-8").read()
    idx = src.find("append_pending(added)")
    assert idx > 0
    window = src[max(0, idx - 350) : idx]
    assert "ARIA2_COMPLETE_REFRESH_MEDIA" in window, window
    assert "ARIA2_DOWNLOAD_COMPLETE_NOTIFY" in window
    print("OK aria2 pending gate")


def test_aria2_do_action_signature():
    from plugins.aria2 import Aria2

    a = Aria2(quiet=True)
    # 无 rpc 时 pauseAll 应返回错误而非伪成功
    a.rpc_url = "http://127.0.0.1:9/jsonrpc"
    a.secret = ""
    result, err = a.do_action("pauseAll")
    assert result is None and err, (result, err)
    result, err = a.do_action("retry", "")
    assert err == "缺少 gid"
    print("OK aria2 do_action errors")


if __name__ == "__main__":
    test_migration()
    test_load_plugins()
    test_legacy_plugin_flags()
    test_magic_rename_ee()
    test_notify_task_invalid_dedupe()
    test_openlist_sync_rapid_only()
    test_aria2_pending_gate()
    test_aria2_do_action_signature()
    print("ALL PASSED")
