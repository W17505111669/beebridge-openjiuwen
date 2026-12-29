"""Windows 原生 WinRT OCR 辅助模块（基于 Windows.Media.Ocr，非 Windows 自动降级为空列表）。"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

logger = logging.getLogger(__name__)

_WINRT_OCR_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$pngPath = $env:BEEBRIDGE_OCR_PNG_PATH
if ([string]::IsNullOrWhiteSpace($pngPath) -or -not (Test-Path -LiteralPath $pngPath)) {
    Write-Output '[]'
    exit 0
}

Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await-WinRT {
    param(
        [Parameter(Mandatory=$true)]$AsyncOp,
        [Parameter(Mandatory=$true)][Type]$ResultType
    )
    $netTask = $asTaskGeneric.MakeGenericMethod($ResultType).Invoke($null, @($AsyncOp))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

[Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime] | Out-Null

$fileStream = [System.IO.File]::OpenRead($pngPath)
$stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($fileStream)
try {
    $decoder = Await-WinRT ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await-WinRT ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $imgW = [double]$bitmap.PixelWidth
    $imgH = [double]$bitmap.PixelHeight
    if ($imgW -le 0 -or $imgH -le 0) {
        Write-Output '[]'
        exit 0
    }

    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    if ($null -eq $engine) {
        foreach ($tag in @('zh-Hans-CN', 'en-US')) {
            try {
                $lang = New-Object Windows.Globalization.Language($tag)
                if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($lang)) {
                    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
                    if ($null -ne $engine) { break }
                }
            } catch {
                continue
            }
        }
    }
    if ($null -eq $engine) {
        Write-Output '[]'
        exit 0
    }

    $ocrResult = Await-WinRT ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $items = New-Object System.Collections.Generic.List[object]
    foreach ($line in $ocrResult.Lines) {
        foreach ($word in $line.Words) {
            $txt = [string]$word.Text
            if ([string]::IsNullOrWhiteSpace($txt)) { continue }
            $rect = $word.BoundingRect
            $rx = [Math]::Max(0.0, [Math]::Min(1.0, [double]$rect.X / $imgW))
            $ry = [Math]::Max(0.0, [Math]::Min(1.0, [double]$rect.Y / $imgH))
            $rw = [Math]::Max(0.0, [Math]::Min(1.0 - $rx, [double]$rect.Width / $imgW))
            $rh = [Math]::Max(0.0, [Math]::Min(1.0 - $ry, [double]$rect.Height / $imgH))
            if ($rw -gt 0.0 -and $rh -gt 0.0) {
                $items.Add(@{
                    text = $txt.Trim()
                    rel_bbox = @(
                        [Math]::Round($rx, 4),
                        [Math]::Round($ry, 4),
                        [Math]::Round($rw, 4),
                        [Math]::Round($rh, 4)
                    )
                })
            }
        }
    }
    Write-Output (ConvertTo-Json -InputObject $items.ToArray() -Compress -Depth 4)
} finally {
    if ($null -ne $stream) {
        $stream.Dispose()
    }
    if ($null -ne $fileStream) {
        $fileStream.Dispose()
    }
}
"""


def _normalize_bbox(raw_bbox: Any) -> Tuple[float, float, float, float] | None:
    if not isinstance(raw_bbox, (list, tuple)) or len(raw_bbox) != 4:
        return None
    try:
        rx = max(0.0, min(1.0, float(raw_bbox[0])))
        ry = max(0.0, min(1.0, float(raw_bbox[1])))
        rw = max(0.0, min(1.0 - rx, float(raw_bbox[2])))
        rh = max(0.0, min(1.0 - ry, float(raw_bbox[3])))
    except (TypeError, ValueError) as exc:
        logger.debug("Ignoring invalid OCR rel_bbox %r: %s", raw_bbox, exc)
        return None
    if rw <= 0.0 or rh <= 0.0:
        return None
    return (round(rx, 4), round(ry, 4), round(rw, 4), round(rh, 4))


def extract_ocr_words_from_png(png_bytes: bytes, timeout_s: float = 5.0) -> List[Dict[str, Any]]:
    """使用 Windows 原生 WinRT OCR 从 PNG 字节中提取带归一化坐标的文字词框列表。"""
    if sys.platform != "win32" or not png_bytes:
        return []

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp_file:
            tmp_file.write(png_bytes)
            tmp_path = Path(tmp_file.name)

        env = dict(os.environ)
        env["BEEBRIDGE_OCR_PNG_PATH"] = str(tmp_path)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                _WINRT_OCR_SCRIPT,
            ],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(1.0, float(timeout_s)),
            check=False,
            creationflags=creationflags,
        )
        if proc.returncode != 0:
            logger.debug(
                "Windows OCR PowerShell returned code=%s stderr=%s",
                proc.returncode,
                (proc.stderr or "").strip()[:300],
            )
            return []

        raw_stdout = (proc.stdout or "").strip()
        if not raw_stdout:
            return []
        parsed = json.loads(raw_stdout)
        entries = [parsed] if isinstance(parsed, dict) else parsed
        if not isinstance(entries, list):
            logger.debug("Windows OCR emitted unexpected JSON type: %s", type(entries).__name__)
            return []

        results: List[Dict[str, Any]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            text = str(entry.get("text") or "").strip()
            bbox = _normalize_bbox(entry.get("rel_bbox"))
            if text and bbox is not None:
                results.append({"text": text, "rel_bbox": bbox})
        return results
    except subprocess.TimeoutExpired:
        logger.debug("Windows OCR timed out after %.2fs", float(timeout_s))
        return []
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        logger.debug("Windows OCR failed: %s", exc)
        return []
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError as exc:
                logger.debug("Failed to unlink temporary OCR PNG %s: %s", tmp_path, exc)
