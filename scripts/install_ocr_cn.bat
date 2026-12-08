@echo off
chcp 65001 >nul
setlocal
title OpenLawyer Windows 一键环境配置与离线 OCR 检测

cd /d "%~dp0\.."
set "REPO_ROOT=%CD%"

echo ============================================================
echo  OpenLawyer（数字律师） Windows 离线 OCR 安装与一键实机检测
echo  当前仓库路径: %REPO_ROOT%
echo ============================================================
echo.

where py >nul 2>nul
if %errorlevel%==0 (
    set "PY=py -3"
) else (
    where python >nul 2>nul
    if %errorlevel%==0 (
        set "PY=python"
    ) else (
        echo [错误] 未检测到 Python 3！请先从 python.org 安装 Python 3.9+（勾选 Add Python to PATH）。
        pause
        exit /b 1
    )
)

echo [1/4] 正在通过国内清华镜像安装离线 OCR 引擎 (pymupdf + rapidocr-onnxruntime)...
%PY% -m pip install --upgrade "pymupdf>=1.24" "rapidocr-onnxruntime>=1.3" -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 (
    echo.
    echo [失败] 依赖安装失败，请检查网络连接后重试。
    pause
    exit /b 1
)

echo.
echo [2/4] 正在将 openlawyer 注册到本机 Python 环境...
%PY% -m pip install -e "%REPO_ROOT%" --no-deps -i https://pypi.tuna.tsinghua.edu.cn/simple >nul 2>nul

echo.
echo [3/4] 正在检查并同步 Hermes 技能目录 (如已安装 Hermes)...
if exist "%USERPROFILE%\.hermes" (
    if not exist "%USERPROFILE%\.hermes\skills\legal\openlawyer" (
        mkdir "%USERPROFILE%\.hermes\skills\legal\openlawyer"
    )
    copy /Y "%REPO_ROOT%\skills\openlawyer\SKILL.md" "%USERPROFILE%\.hermes\skills\legal\openlawyer\SKILL.md" >nul
    echo       已自动同步 SKILL.md 到 %USERPROFILE%\.hermes\skills\legal\openlawyer\SKILL.md
) else (
    echo       未检测到 %%USERPROFILE%%\.hermes 目录，跳过技能复制（测试时模型将直接读取仓库内技能文件）。
)

echo.
echo [4/4] 正在运行 Windows 离线 OCR 探活与 10 万字两阶段内核自检...
%PY% "%REPO_ROOT%\benchmarks\run_platform_check.py"
if errorlevel 1 (
    echo.
    echo [提示] 自检过程出现异常，请把上方日志拍照或复制发回排查。
    pause
    exit /b 1
)

echo.
echo ============================================================
echo  全部准备就绪！请把上方 PLATFORM_CHECK_RESULT 区块复制保存，
echo  接着即可打开 Hermes + DeepSeek 粘贴 Windows B组 / A组 测试口令！
echo ============================================================
pause
