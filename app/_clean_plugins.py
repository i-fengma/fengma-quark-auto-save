# 清理非当前系统和架构的模块

import platform
import os
import shutil

PLUGINS_DIR = "plugins"


def _remove_path(path):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.exists(path):
        os.remove(path)


def clean_plugins():
    arch = platform.machine()
    system = platform.system()
    sys_ext = "pyd" if system == "Windows" else "so"

    for f in os.listdir(PLUGINS_DIR):
        path = os.path.join(PLUGINS_DIR, f)
        if f.endswith(f".{sys_ext}"):
            if f".{arch}" in f:
                new_f = f.replace(f".{arch}", "")
                print(f"Renaming: {f} -> {new_f}")
                os.rename(path, os.path.join(PLUGINS_DIR, new_f))
            else:
                print(f"Removing: {f}")
                _remove_path(path)

        elif f.endswith(".py") or f.endswith(".json"):
            print(f"Keeping: {f}")

        else:
            # __pycache__、杂项文件/目录
            print(f"Removing: {f}")
            _remove_path(path)


if __name__ == "__main__":
    clean_plugins()
