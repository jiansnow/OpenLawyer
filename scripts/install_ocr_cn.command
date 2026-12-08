#!/bin/bash
# OpenLawyer 跨平台离线 OCR 安装（macOS / Linux）
# 用法：双击本文件，或 sh install_ocr_cn.command
set -e

echo "============================================"
echo " OpenLawyer 跨平台离线 OCR 安装"
echo " 清华镜像：pymupdf + rapidocr-onnxruntime"
echo "============================================"
echo

PYTHON="${PYTHON:-python3}"
if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "[错误] 没有找到 $PYTHON。请先安装 Python 3.9 或更高版本。"
  exit 1
fi

echo "[1/2] 使用清华镜像安装依赖..."
"$PYTHON" -m pip install --upgrade "pymupdf>=1.24" "rapidocr-onnxruntime>=1.3" \
  -i https://pypi.tuna.tsinghua.edu.cn/simple

echo
echo "[2/2] 自检 OCR 后端..."
"$PYTHON" -c "import pymupdf; import rapidocr_onnxruntime; print('pymupdf', pymupdf.__doc__.splitlines()[0]); print('rapidocr_onnxruntime OK')" || {
  echo "[警告] 安装完成但导入自检失败，请把上面的错误发给技术支持。"
  exit 1
}

echo
echo "安装完成。现在可以运行："
echo "  python3 -m openlawyer ocr-doctor"
