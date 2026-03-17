#!/bin/bash
# 启动脚本：自动加载 secrets 并启动服务

# 切换到脚本所在目录
cd "$(dirname "$0")"

# 激活虚拟环境（如果需要）
if [ -d ".venv" ]; then
    source .venv/bin/activate
fi

# 加载环境变量
if [ -f "secrets" ]; then
    source secrets
    echo "✓ 已加载 secrets 文件"
else
    echo "⚠️  警告：secrets 文件不存在，请先从 secrets.example 复制并填写"
    exit 1
fi

# 启动服务
echo "启动诊断服务..."
python manage.py runserver
