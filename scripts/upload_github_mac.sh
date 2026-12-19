#!/usr/bin/env bash
# 合规上传本 Fork 到 GitHub（AGPL-3.0 + 上游致谢）
# 用法（在 Mac 上）:
#   cd /path/to/Docker/quark-auto-save
#   bash scripts/upload_github_mac.sh
#
# 删除 GitHub 上旧仓库，再用当前代码重建上传:
#   REPLACE=1 bash scripts/upload_github_mac.sh
#
# 可选: REPO_NAME=fengma-quark-auto-save VISIBILITY=public bash scripts/upload_github_mac.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

REPO_NAME="${REPO_NAME:-fengma-quark-auto-save}"
VISIBILITY="${VISIBILITY:-public}"   # public | private
BRANCH="${BRANCH:-main}"
REPLACE="${REPLACE:-0}"              # 1=删除已有仓库后重建

echo "==> 检查 git / gh"
command -v git >/dev/null || { echo "请先安装 Git: xcode-select --install 或 brew install git"; exit 1; }
command -v gh >/dev/null || { echo "请先安装 GitHub CLI: brew install gh"; exit 1; }

if ! gh auth status >/dev/null 2>&1; then
  echo "==> 需要登录 GitHub（浏览器授权）"
  gh auth login
fi

# 合并忽略规则（避免提交密钥）
if [ -f gitignore.upload ]; then
  if [ -f .gitignore ]; then
    awk '!seen[$0]++' .gitignore gitignore.upload > .gitignore.new 2>/dev/null \
      || cat .gitignore gitignore.upload | awk '!seen[$0]++' > .gitignore.new
    mv .gitignore.new .gitignore
  else
    cp gitignore.upload .gitignore
  fi
fi

# 合规文件必须存在
for f in LICENSE README.md NOTICE; do
  [ -f "$f" ] || { echo "缺少 $f，中止（AGPL 合规需要）"; exit 1; }
done

# 扫描疑似密钥（粗检；忽略源码里对 Cookie 字段名的字符串判断）
echo "==> 粗检疑似密钥…"
_hits=$(
  grep -RInE --exclude-dir=.git --exclude-dir=__pycache__ \
    --exclude='*.md' --exclude='upload_github_mac.sh' --exclude='NOTICE' \
    '(rpc-secret=[^\"'\''[:space:]]+|CF_Token=[A-Za-z0-9_-]{20,}|ADMIN_PASSWORD=[^\"'\''[:space:]]{8,}|sk-[A-Za-z0-9]{20,}|__puus=[A-Za-z0-9_%-]{30,}|__pus=[A-Za-z0-9_%-]{30,}|__uid=[0-9]{5,})' . 2>/dev/null \
    | grep -vE 'Your pan\.quark\.cn Cookie|示例|in text or|if ".*__pu' \
    | head -20 || true
)
if [ -n "$_hits" ]; then
  echo "⚠ 发现疑似真实密钥片段，请清理后再上传。命中："
  printf '%s\n' "$_hits"
  exit 1
fi

OWNER="$(gh api user -q .login)"
FULL="$OWNER/$REPO_NAME"
echo "==> 目标仓库: https://github.com/$FULL  ($VISIBILITY)"

# REPLACE=1：优先删库重建；无 delete_repo 权限则改为强制推送覆盖
FORCE_PUSH=0
if [ "$REPLACE" = "1" ] && gh repo view "$FULL" >/dev/null 2>&1; then
  echo "==> REPLACE=1：尝试删除已有仓库 $FULL"
  if gh repo delete "$FULL" --yes 2>/tmp/gh_del_err.txt; then
    git remote remove origin 2>/dev/null || true
    echo "==> 旧仓库已删除"
  else
    echo "==> 无法删除仓库（多半缺 delete_repo 权限），改为强制推送覆盖当前代码"
    cat /tmp/gh_del_err.txt 2>/dev/null || true
    FORCE_PUSH=1
  fi
fi

# 干净提交：REPLACE 时重建本地 git 历史
if [ "$REPLACE" = "1" ]; then
  echo "==> 用当前目录重建 git 历史 ($BRANCH)"
  rm -rf .git
  git init -b "$BRANCH"
fi

if [ ! -d .git ]; then
  echo "==> git init ($BRANCH)"
  git init -b "$BRANCH"
fi

git add -A
# 确保不把上级脚本目录误加进来
git reset -q -- ../auto_*.sh 2>/dev/null || true

if git diff --cached --quiet 2>/dev/null && git rev-parse HEAD >/dev/null 2>&1; then
  echo "==> 无新变更需要提交"
else
  git commit -m "$(cat <<'EOF'
Publish AGPL-3.0 fork of Cp0204/quark-auto-save.

Include OpenList sync (rapid-only), task invalid notify, media save-rule presets, and Mac/container deploy notes.
EOF
)" || true
fi

if gh repo view "$FULL" >/dev/null 2>&1; then
  echo "==> 仓库已存在，设置 remote 并推送当前代码"
  git remote remove origin 2>/dev/null || true
  git remote add origin "https://github.com/$FULL.git"
  if [ "$REPLACE" = "1" ] || [ "$FORCE_PUSH" = "1" ]; then
    git push -u origin "$BRANCH" --force
  else
    git push -u origin "$BRANCH" || git push -u origin HEAD:"$BRANCH"
  fi
else
  echo "==> 创建仓库并推送"
  gh repo create "$REPO_NAME" \
    --"$VISIBILITY" \
    --source=. \
    --remote=origin \
    --push \
    --description "AGPL-3.0 fork of Cp0204/quark-auto-save (Mac/OpenList/Aria2 enhancements). Not official."
fi

echo
echo "✅ 完成: https://github.com/$FULL"
echo "   协议: AGPL-3.0 | 上游: https://github.com/Cp0204/quark-auto-save"
echo "   请在 GitHub 仓库 About 中保留 AGPL 标识；勿删除 LICENSE / NOTICE / README 致谢。"
