# -*- coding: utf-8 -*-
"""OpenLawyer OCR 后端脚本目录。

- ``mac_vision.swift``：macOS PDFKit + Vision，系统自带的 ``/usr/bin/swift`` 可解释执行，
  也可由 ``ocr_engine`` 用 ``swiftc -O`` 编译到 ``~/.cache/openlawyer/bin/``。
- ``win_ocr.ps1``：Windows 10/11 ``Windows.Media.Ocr`` 零 pip 兜底。
"""
