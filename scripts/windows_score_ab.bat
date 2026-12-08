@echo off
chcp 65001 >nul
setlocal
title OpenLawyer Windows A/B 评测自动打分器

cd /d "%~dp0\.."
set "REPO_ROOT=%CD%"
set "OUT_TXT=%REPO_ROOT%\benchmarks\windows_ab_scores.txt"

where py >nul 2>nul
if %errorlevel%==0 (
    set "PY=py -3"
) else (
    set "PY=python"
)

echo ============================================================ > "%OUT_TXT%"
echo  OpenLawyer Windows A/B 实测成绩单 >> "%OUT_TXT%"
echo ============================================================ >> "%OUT_TXT%"

if exist "%REPO_ROOT%\benchmarks\win_group_B\03_deliverables_restored" (
    echo. >> "%OUT_TXT%"
    echo [Windows Group B - OpenLawyer 全链路] >> "%OUT_TXT%"
    %PY% "%REPO_ROOT%\benchmarks\score_submission.py" --group B --submission "%REPO_ROOT%\benchmarks\win_group_B\03_deliverables_restored" >> "%OUT_TXT%" 2>&1
) else (
    echo [提示] 未找到 win_group_B\03_deliverables_restored，请确认 B 组已跑完。 >> "%OUT_TXT%"
)

if exist "%REPO_ROOT%\benchmarks\win_group_A" (
    echo. >> "%OUT_TXT%"
    echo [Windows Group A - 裸喂对照组] >> "%OUT_TXT%"
    %PY% "%REPO_ROOT%\benchmarks\score_submission.py" --group A --submission "%REPO_ROOT%\benchmarks\win_group_A" >> "%OUT_TXT%" 2>&1
) else (
    echo [提示] 未找到 win_group_A，请确认 A 组已跑完。 >> "%OUT_TXT%"
)

type "%OUT_TXT%"
echo.
echo ============================================================
echo  成绩单已自动保存到: %OUT_TXT%
echo  即将自动用记事本打开，全选复制发回即可！
echo ============================================================
start notepad.exe "%OUT_TXT%"
pause
