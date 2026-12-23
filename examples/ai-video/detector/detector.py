#!/usr/bin/env python3
"""検出機（SkyWay Python SDK）

ブラウザが publish したカメラ映像を subscribe し、数秒ごとの短い動画（クリップ）にして LLM に渡し、
検知結果を DataStream でブラウザに送り返します。
LLM に渡すプロンプトは、ブラウザが publish した DataStream を subscribe して受け取ります。

使い方:
    python detector.py

環境変数（.env ファイルにも書けます）:
    SKYWAY_APP_ID     - アプリケーションID（必須）
    SKYWAY_SECRET_KEY - シークレットキー（必須）
    GEMINI_API_KEY    - Gemini API の API キー（未設定の場合、LLM はモックで動作）
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import signal
import time
import uuid
from fractions import Fraction

import av
import jwt
from aiortc.mediastreams import MediaStreamError, MediaStreamTrack
from av import VideoFrame
from dotenv import load_dotenv

from skyway.exception import SkyWayError
from skyway.room import (
    ContentType,
    LocalDataStream,
    LocalRoomMember,
    Publication,
    RemoteDataStream,
    RemoteMediaStream,
    SkyWayContext,
    StreamPublishedEvent,
)

from llm import analyze_video

# ▼▼▼ 書き換える設定 ▼▼▼
# 参加する Room の名前です。ブラウザ側（browser/main.js）の ROOM_NAME と同じ値にしてください。
ROOM_NAME = "ai-video-sample-room"
# ▲▲▲ ここまで ▲▲▲

# Room に参加するときに設定する Member の metadata です。
# ブラウザはこの値を見て、検知結果の DataStream を publish している検出機を見分けます。
# ブラウザ側（browser/main.js）の DETECTOR_METADATA と同じ値にしてください。
DETECTOR_METADATA = "detector"

# LLM に送る動画（クリップ）1 本の長さ（秒）
CLIP_DURATION_SEC = 5.0
# クリップのフレームレート。受信した映像からこの間隔でフレームを間引きます。
# 小さいほど送信が速く、API の費用も抑えられます。
CLIP_FPS = 5
# ブラウザからプロンプトが届いていないときに使うプロンプト
DEFAULT_PROMPT = "手を振っている人がいたら通知してください"
# クリップの長辺の最大サイズ（px）。小さいほど送信が速く、API の費用も抑えられます。
MAX_CLIP_SIZE = 640

TOKEN_EXPIRY_SECONDS = 60 * 60


def generate_auth_token() -> str:
    app_id = os.environ.get("SKYWAY_APP_ID")
    secret_key = os.environ.get("SKYWAY_SECRET_KEY")
    if not app_id or not secret_key:
        raise SystemExit(
            "エラー: SKYWAY_APP_ID と SKYWAY_SECRET_KEY を設定してください。"
        )
    issued_at = int(time.time())
    payload = {
        "jti": str(uuid.uuid4()),
        "iat": issued_at,
        "exp": issued_at + TOKEN_EXPIRY_SECONDS,
        "version": 3,
        "scope": {
            "appId": app_id,
            "rooms": [
                {
                    "name": ROOM_NAME,
                    "methods": ["create"],
                    "member": {
                        "name": "*",
                        "methods": ["publish", "subscribe"],
                    },
                },
            ],
        },
    }
    return jwt.encode(payload, secret_key, algorithm="HS256")


def encode_mp4(frames: list[VideoFrame]) -> bytes:
    """映像フレームの並びを、LLM に送るための MP4（H.264）の動画に変換する。"""
    # 長辺が MAX_CLIP_SIZE に収まるよう縮小します（H.264 の制約で、幅と高さは偶数にします）
    scale = min(1.0, MAX_CLIP_SIZE / max(frames[0].width, frames[0].height))
    width = max(2, int(frames[0].width * scale) // 2 * 2)
    height = max(2, int(frames[0].height * scale) // 2 * 2)

    buffer = io.BytesIO()
    with av.open(buffer, mode="w", format="mp4") as container:
        stream = container.add_stream("libx264", rate=CLIP_FPS)
        stream.width = width
        stream.height = height
        stream.pix_fmt = "yuv420p"
        for index, frame in enumerate(frames):
            resized = frame.reformat(width=width, height=height, format="yuv420p")
            resized.pts = index
            resized.time_base = Fraction(1, CLIP_FPS)
            container.mux(stream.encode(resized))
        container.mux(stream.encode())
    return buffer.getvalue()


async def analyze_and_notify(
    frames: list[VideoFrame], prompt: str, data_stream: LocalDataStream
) -> None:
    """クリップを LLM で解析し、結果を DataStream でブラウザに送る。"""
    try:
        # 動画への変換は時間がかかるため、映像の受信を止めないよう別スレッドで行います
        mp4 = await asyncio.to_thread(encode_mp4, frames)
        result = await analyze_video(mp4, prompt)
        print(f"[検知結果] detected={result.detected} {result.message}")
        data_stream.write(
            json.dumps(
                {
                    "detected": result.detected,
                    "message": result.message,
                    "prompt": prompt,
                },
                ensure_ascii=False,
            )
        )
    except Exception as e:
        print(f"映像の解析に失敗しました: {e!r}")


async def receive_prompt(
    member: LocalRoomMember, publication: Publication, prompts: dict[str, str]
) -> None:
    """ブラウザが publish した DataStream を subscribe し、届いたプロンプトを prompts に保存する。"""
    try:
        subscription = await member.subscribe(publication.id)
    except SkyWayError as e:
        print(f"プロンプトの subscribe に失敗しました: {e.detail}")
        return
    if not isinstance(subscription.stream, RemoteDataStream):
        return
    publisher_id = publication.publisher_id

    # ブラウザは同じプロンプトを定期的に送ってくるため、内容が変わったときだけ表示します
    @subscription.stream.on("data")
    def on_data(data: object) -> None:
        if not isinstance(data, str) or data.strip() == "":
            return
        if prompts.get(publisher_id) != data:
            print(f"プロンプトを受信しました: {data}")
        prompts[publisher_id] = data


async def detect(
    member: LocalRoomMember,
    publication: Publication,
    data_stream: LocalDataStream,
    prompts: dict[str, str],
) -> None:
    """映像を subscribe し、CLIP_DURATION_SEC ごとのクリップにして解析する。"""
    try:
        subscription = await member.subscribe(publication.id)
    except SkyWayError as e:
        print(f"映像の subscribe に失敗しました: {e.detail}")
        return
    if not isinstance(subscription.stream, RemoteMediaStream):
        return
    # 受信した映像には、aiortc の MediaStreamTrack を通じてアクセスできます
    track: MediaStreamTrack = subscription.stream.track
    print(f"映像の受信を開始しました (publication: {publication.id})")

    analysis: asyncio.Task[None] | None = None
    clip_frames: list[VideoFrame] = []
    # クリップの開始時刻。最初のフレームを受信した時点から計り始めます
    clip_started_at: float | None = None
    try:
        while True:
            frame = await track.recv()
            if not isinstance(frame, VideoFrame):
                continue
            now = time.monotonic()
            if clip_started_at is None:
                clip_started_at = now
            if now - clip_started_at >= CLIP_DURATION_SEC:
                # クリップ 1 本分のフレームが溜まったら、LLM で解析します。
                # 前回の解析がまだ終わっていなければ、このクリップは解析せずに捨てます
                if analysis is None or analysis.done():
                    # プロンプトは、映像を publish しているブラウザから届いたものを使います
                    prompt = prompts.get(publication.publisher_id, DEFAULT_PROMPT)
                    analysis = asyncio.create_task(
                        analyze_and_notify(clip_frames, prompt, data_stream)
                    )
                clip_frames = []
                clip_started_at = now
            # 受信したフレームを CLIP_FPS に間引きながら、クリップ用に溜めていきます
            if now - clip_started_at >= len(clip_frames) / CLIP_FPS:
                clip_frames.append(frame)
    except MediaStreamError:
        print(f"映像の受信が終了しました (publication: {publication.id})")
    finally:
        if analysis is not None:
            analysis.cancel()
        # Python SDK β版（0.4.0）には unsubscribe がないため、別の映像に切り替えた後も、
        # 元の映像の subscribe は Room から退出するまで残ります


async def main() -> None:
    load_dotenv()

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    try:
        loop.add_signal_handler(signal.SIGINT, stop_event.set)
        loop.add_signal_handler(signal.SIGTERM, stop_event.set)
    except (NotImplementedError, RuntimeError):
        pass

    context: SkyWayContext | None = None
    member: LocalRoomMember | None = None
    detect_task: asyncio.Task[None] | None = None
    # ブラウザから届いたプロンプト（キーはブラウザの Member ID）
    prompts: dict[str, str] = {}
    # プロンプトの subscribe を行っているタスク
    prompt_tasks: set[asyncio.Task[None]] = set()
    try:
        context = SkyWayContext()
        await context.setup(generate_auth_token())

        room = await context.find_or_create_room(ROOM_NAME)
        member = await room.join(metadata=DETECTOR_METADATA)
        print(f"Room「{ROOM_NAME}」に参加しました (member: {member.id})")

        # 検知結果をブラウザに送るための DataStream を publish します
        data_stream = LocalDataStream()
        await member.publish(data_stream)

        def handle_publication(publication: Publication) -> None:
            """ブラウザの Publication を subscribe する。

            DataStream であればプロンプトの受信を、映像であればその映像を対象に検知を始める。
            """
            nonlocal detect_task
            if publication.publisher_id == member.id:
                return
            if publication.content_type == ContentType.DATA:
                task = asyncio.create_task(receive_prompt(member, publication, prompts))
                prompt_tasks.add(task)
                task.add_done_callback(prompt_tasks.discard)
                return
            if publication.content_type != ContentType.VIDEO:
                return
            # 検知の対象にする映像は 1 つだけです。新しい映像が publish されたら、そちらに切り替えます
            if detect_task is not None:
                detect_task.cancel()
            detect_task = asyncio.create_task(
                detect(member, publication, data_stream, prompts)
            )

        @room.on("stream_published")
        def on_stream_published(event: StreamPublishedEvent) -> None:
            publication = room.publications.get(event.publication_id)
            if publication is not None:
                handle_publication(publication)

        # 参加した時点で既に publish されている DataStream と映像も対象にします
        for publication in list(room.publications.values()):
            handle_publication(publication)

        print("ブラウザからの映像を待っています... (Ctrl+C で終了)")
        await stop_event.wait()
    finally:
        tasks = [*prompt_tasks]
        if detect_task is not None:
            tasks.append(detect_task)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if member is not None:
            try:
                await member.leave()
            except Exception as e:
                print(f"Room からの退出に失敗しました: {e}")
        if context is not None:
            await context.dispose()


if __name__ == "__main__":
    asyncio.run(main())
