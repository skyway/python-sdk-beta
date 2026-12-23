# SkyWay Python SDK AI映像サンプル

SkyWay Python SDK（β版）のサンプルアプリです。
ブラウザのカメラ映像を Python の検出機に送り、LLM で解析した検知結果（手を振っている人がいるかなど）をブラウザに通知します。

```
ブラウザ (JavaScript SDK)                     検出機 (Python SDK)
  カメラ映像 ── VideoStream (P2P) ──────────▶ 約5秒ごとの動画にして LLM で解析
  プロンプト ── DataStream ─────────────────▶ 解析に使うプロンプト
  通知を表示 ◀──────────── DataStream ────── 検知結果 (JSON)
```

| ディレクトリ | 内容 |
| --- | --- |
| [browser/](browser/) | ブラウザで動くアプリ（HTML + JavaScript、SDK は CDN から読み込み） |
| [detector/](detector/) | 検出機（Python 3.11 以上、`skyway-room`） |

> **Gemini を使える環境がなくても、モックで動作します。**
> 環境変数 `GEMINI_API_KEY` が未設定の場合、[detector/llm.py](detector/llm.py) の `analyze_video` はダミーの結果を返します。
> 映像が暗いとき（カメラを手で覆ったとき）に「検知した」ことにするので、通知までの一連の流れを確認できます。
> `GEMINI_API_KEY` を設定すると、動画を Gemini（Gemini API の REST API）に直接渡して解析します。

## 準備

1. [SkyWay コンソール](https://console.skyway.ntt.com/)でアプリケーションIDとシークレットキーを取得します。
2. Room 名を決め、次の 2 か所の `ROOM_NAME` を同じ値に書き換えます。
   - [browser/main.js](browser/main.js)
   - [detector/detector.py](detector/detector.py)

## 検出機（Python）の起動

```bash
cd detector
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # SKYWAY_APP_ID と SKYWAY_SECRET_KEY を記入する（GEMINI_API_KEY は任意）
python detector.py
```

### Gemini を使う場合

1. [Google AI Studio](https://aistudio.google.com/apikey) で Gemini API の API キーを作成します。
2. `detector/.env` の `GEMINI_API_KEY` に API キーを記入して、検出機を起動し直します。

API キーは秘密情報です。リポジトリにコミットしないでください（`.env` は `.gitignore` に入っています）。

Gemini の呼び出しには料金が発生する場合があります。既定では 5 秒ごとに 1 回（1 分間に約 12 回）呼び出します。

## ブラウザアプリの起動

1. [browser/main.js](browser/main.js) の `APP_ID` と `SECRET_KEY` を記入します。
   - シークレットキーをブラウザのコードに書くのは、サンプルを手軽に試すための簡易的な方法です。実際のアプリでは、トークンをサーバーで生成してください。
2. ローカルサーバーを起動します。

   ```bash
   python -m http.server 8080 --bind 127.0.0.1 --directory browser
   ```

3. ブラウザで http://localhost:8080 を開き、カメラの使用を許可します。
4. 検知したい内容（プロンプト）を入力し、「参加して映像を送信」を押します。
5. 約 5 秒ごとに検知結果が表示されます。カメラを手で覆うと、モックの検知が通知されます。

検出機とブラウザは、どちらを先に起動しても構いません。

## 仕組み

- **映像の送受信**: ブラウザが `VideoStream` を P2P で publish し、検出機が subscribe します。検出機は aiortc の `MediaStreamTrack` からフレームを取り出し、`CLIP_DURATION_SEC`（既定 5 秒）ごとに MP4（H.264、5fps、長辺 640px）の短い動画にまとめて LLM に渡します。前の動画の解析が終わっていない場合、その回の動画は解析せずに捨てます。
- **LLM の呼び出し**: 動画を base64 にして Gemini API の REST API（`generateContent`）で Gemini に直接渡し、`detected` と `message` を JSON で受け取ります。モデルは環境変数 `GEMINI_MODEL`（既定は `gemini-3.5-flash-lite`）で変更できます。
- **プロンプトの受け渡し**: ブラウザが `LocalDataStream` を publish してプロンプトを文字列で送り、検出機はこれを subscribe して `RemoteDataStream` の `data` イベントで受け取ります。「プロンプトを更新」で参加後も変更できます。
  - DataStream のデータは、送信した時点で subscribe している相手にしか届きません。検出機が後から起動した場合にも伝わるよう、ブラウザは同じプロンプトを 1 秒ごとに送り直します。
  - 検出機は、プロンプトが届くまでは既定のプロンプト（`DEFAULT_PROMPT`）を使います。
- **検知結果の通知**: 検出機が `LocalDataStream` を publish し、`{"detected": true, "message": "...", "prompt": "..."}` の JSON を送ります。ブラウザはこれを subscribe して画面に表示します。
  - 検出機は Member の metadata に `detector` を設定して Room に参加します。ブラウザはこの値を見て、検出機の DataStream だけを subscribe します。
- 検出機が対象にする映像は 1 つだけです。新しい映像が publish されると、そちらに切り替わります。
