# SkyWay Python SDK Pipecat 連携サンプル

[Pipecat](https://github.com/pipecat-ai/pipecat) で作成した音声対話 bot を、SkyWay の Room に参加させるサンプルです。bot は Room に参加している Member の音声を聞き取り、音声で応答します。

音声認識、応答の生成、音声合成には [Gemini API](https://ai.google.dev/gemini-api/docs) を利用します。

## 準備

- SkyWay のアプリケーション ID とシークレットキー
- [Google AI Studio](https://aistudio.google.com/apikey) で発行した Gemini API キー

## インストール

```bash
pip install -r requirements.txt
```

## 実行方法

以下の環境変数を設定します。

| 環境変数 | 説明 |
| --- | --- |
| `SKYWAY_APP_ID` | SkyWay のアプリケーション ID |
| `SKYWAY_SECRET_KEY` | SkyWay のシークレットキー |
| `GOOGLE_API_KEY` | Gemini API キー |

サンプルを実行します。

```bash
python pipecat_example.py
```

bot は `pipecat` という name の Room に、`pipecat-bot` という name の Member として参加します。

## bot と会話する

bot と会話するには、同じ Room に参加するクライアントとして他の SDK が必要です。あらかじめ、[他の SDK のサンプルコード](https://skyway.ntt.com/ja/docs/sample-code/)などを参考に、音声の送信（publish）および受信（subscribe）を行うアプリケーションを準備してください。

複数の Member が音声を Publish する Room では、すべての Member の音声を合成して bot に渡します。

bot 以外の Member が全員 Room から退出すると、bot も終了します。Room が close された場合や、通信の切断などで bot が Room から退出させられた場合も、bot は終了します。
