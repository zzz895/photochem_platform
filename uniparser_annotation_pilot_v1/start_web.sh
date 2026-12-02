#!/usr/bin/env bash
set -e
cd -- "$(dirname -- "$0")"
command -v python >/dev/null || { echo "请先 conda activate photochem-platform" >&2; exit 1; }
read -rsp "提取网页访问密码（必填）：" WORKFLOW_UI_PASSWORD; echo
: "${WORKFLOW_UI_PASSWORD:?网页访问密码不能为空}"
export WORKFLOW_UI_PASSWORD
read -rsp 'UniParser API Key：' UNIPARSER_API_KEY; echo
export UNIPARSER_API_KEY
read -rsp '模型 API Key：' LLM_API_KEY; echo
export LLM_API_KEY
read -rsp '标注平台管理员密码：' PLATFORM_ADMIN_PASSWORD; echo
export PLATFORM_ADMIN_PASSWORD
export PLATFORM_URL="${PLATFORM_URL:-http://127.0.0.1:8000}"
export LLM_MODEL="${LLM_MODEL:-deepseek-v4.1-flash}"
python -u web_pipeline.py
