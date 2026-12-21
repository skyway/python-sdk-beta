from pipecat.workers.runner import WorkerRunner
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.pipeline.pipeline import Pipeline
import asyncio
import os
import time
import uuid

import jwt

from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.services.google.gemini_live.stt import GeminiSTTService
from pipecat.services.google.llm import GoogleLLMService
from pipecat.services.google.tts import GeminiTTSService
from pipecat.transcriptions.language import Language
from pipecat.runner.types import RunnerArguments
from skyway.pipecat import SkyWayParams, SkyWayTransport


ROOM_NAME = "pipecat"
TOKEN_EXPIRY_SECONDS = 60 * 60


def _generate_auth_token() -> str:
    issued_at = int(time.time())
    payload = {
        "jti": str(uuid.uuid4()),
        "iat": issued_at,
        "exp": issued_at + TOKEN_EXPIRY_SECONDS,
        "version": 3,
        "scope": {
            "appId": os.environ["SKYWAY_APP_ID"],
            "rooms": [
                {
                    "name": "*",
                    "methods": ["create"],
                    "member": {
                        "name": "*",
                        "methods": ["publish", "subscribe"],
                    },
                },
            ],
        },
    }
    return jwt.encode(payload, os.environ["SKYWAY_SECRET_KEY"], algorithm="HS256")


async def bot(runner_args: RunnerArguments) -> None:
    transport = SkyWayTransport(
        token=_generate_auth_token(),
        room_name=ROOM_NAME,
        member_name="pipecat-bot",
        params=SkyWayParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            # 複数の Member が同時に話しても 1 つの STT で処理できるよう、音声を合成して受信する
            audio_in_user_tracks=False,
        ),
    )

    google_api_key = os.environ["GOOGLE_API_KEY"]

    stt = GeminiSTTService(
        api_key=google_api_key,
        settings=GeminiSTTService.Settings(languages=[Language.JA_JP]),
    )

    tts = GeminiTTSService(
        api_key=google_api_key,
        settings=GeminiTTSService.Settings(language=Language.JA_JP),
    )

    llm = GoogleLLMService(
        api_key=google_api_key,
        settings=GoogleLLMService.Settings(
            system_instruction="あなたは優秀なアシスタントです。ユーザーの質問に対して、正確かつ簡潔に答えてください。"
        ),
    )

    context = LLMContext()

    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        context, user_params=LLMUserAggregatorParams(vad_analyzer=SileroVADAnalyzer())
    )

    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            user_aggregator,
            llm,
            tts,
            transport.output(),
            assistant_aggregator,
        ]
    )

    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
        observers=[],
    )

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(
        transport: SkyWayTransport, client: dict[str, str | None]
    ) -> None:
        if not transport.get_participants():
            await worker.cancel()

    # Room が close された場合や、bot が Room から退出させられた場合も on_disconnected が発火する。
    # Pipeline は自動では終了しないため、ここで終了する
    @transport.event_handler("on_disconnected")
    async def on_disconnected(transport: SkyWayTransport) -> None:
        await worker.cancel()

    runner = WorkerRunner(handle_sigint=True)
    await runner.add_workers(worker)
    await runner.run()


if __name__ == "__main__":
    # Pipecat の開発用ランナー（pipecat.runner.run の main()）は、対応する Transport として
    # SkyWay を選べないため、ランナーを介さずに bot() を直接呼び出す
    asyncio.run(bot(RunnerArguments()))
