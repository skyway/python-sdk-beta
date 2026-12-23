"""LLM による映像の解析

短い動画（MP4）とプロンプトを LLM に渡し、検知結果を受け取ります。
動画をそのまま入力できる Gemini（Gemini 3.5 Flash Lite など）を、Gemini API の REST API で呼び出します。

環境変数 GEMINI_API_KEY が設定されていれば Gemini を呼び出し、
設定されていなければダミーの結果を返すモックで動作します。

環境変数（.env ファイルにも書けます）:
    GEMINI_API_KEY - Gemini API の API キー（未設定の場合はモックで動作）
    GEMINI_MODEL   - 使用するモデル（省略時は DEFAULT_GEMINI_MODEL）
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
from dataclasses import dataclass

import av
import httpx

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_API_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)
GEMINI_TIMEOUT_SEC = 30.0
SYSTEM_INSTRUCTION = (
    "あなたはカメラ映像を監視するアシスタントです。"
    "渡された動画を見て、ユーザーが指定した事象が起きているかを判定してください。"
    "detected には事象が起きているかどうかを、"
    "message には判定の理由を日本語で 1 文で簡潔に入れてください。"
)

# モックが「検知した」とみなす明るさ（0〜255）の上限。カメラを手で覆うと下回ります。
MOCK_DARK_THRESHOLD = 40
# 実際の LLM API の応答時間を模した待ち時間（秒）
MOCK_LATENCY_SEC = 1.0


@dataclass(frozen=True)
class DetectionResult:
    detected: bool
    """プロンプトで指定された事象を検知したかどうか。"""
    message: str
    """検知結果の説明。ブラウザにそのまま表示されます。"""


async def analyze_video(mp4: bytes, prompt: str) -> DetectionResult:
    """短い動画（MP4）とプロンプトを LLM に渡し、検知結果を返す。"""
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        return await _mock_analyze(mp4, prompt)
    return await _analyze_with_gemini(mp4, prompt, api_key)


async def _analyze_with_gemini(
    mp4: bytes, prompt: str, api_key: str
) -> DetectionResult:
    """Gemini API の REST API（generateContent）で、Gemini に動画を直接渡して解析する。"""
    model = os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
    url = GEMINI_API_URL.format(model=model)
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM_INSTRUCTION}]},
        "contents": [
            {
                "role": "user",
                "parts": [
                    # 動画は base64 にしてリクエストに直接埋め込みます（リクエスト全体で 20MB まで）
                    {
                        "inlineData": {
                            "mimeType": "video/mp4",
                            "data": base64.b64encode(mp4).decode("ascii"),
                        }
                    },
                    {"text": prompt},
                ],
            }
        ],
        # 結果をプログラムで扱えるよう、決まった形の JSON で返してもらいます
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": {
                "type": "OBJECT",
                "properties": {
                    "detected": {"type": "BOOLEAN"},
                    "message": {"type": "STRING"},
                },
                "required": ["detected", "message"],
            },
        },
    }
    async with httpx.AsyncClient(timeout=GEMINI_TIMEOUT_SEC) as client:
        response = await client.post(
            url, headers={"x-goog-api-key": api_key}, json=body
        )
    response.raise_for_status()
    text = response.json()["candidates"][0]["content"]["parts"][0]["text"]
    result = json.loads(text)
    return DetectionResult(
        detected=bool(result["detected"]), message=str(result["message"])
    )


async def _mock_analyze(mp4: bytes, prompt: str) -> DetectionResult:
    """ダミーの解析。映像が暗い（カメラを手で覆っている）ときに「検知した」ことにする。"""
    await asyncio.sleep(MOCK_LATENCY_SEC)
    brightness = await asyncio.to_thread(_mean_brightness, mp4)

    if brightness < MOCK_DARK_THRESHOLD:
        return DetectionResult(
            detected=True,
            message=f"[モック] 映像が暗いため「{prompt}」を検知したことにしました"
            f"（明るさ {brightness:.0f}）",
        )
    return DetectionResult(
        detected=False,
        message=f"[モック] 検知なし（明るさ {brightness:.0f}）",
    )


def _mean_brightness(mp4: bytes) -> float:
    """動画全体の平均の明るさ（0〜255）を求める。"""
    total = 0.0
    count = 0
    with av.open(io.BytesIO(mp4), mode="r") as container:
        for frame in container.decode(video=0):
            # 小さなグレースケール画像に縮小してから、画素の平均を取ります
            gray = frame.reformat(width=32, height=32, format="gray")
            pixels = bytes(gray.planes[0])
            total += sum(pixels) / len(pixels)
            count += 1
    return total / count if count else 0.0
