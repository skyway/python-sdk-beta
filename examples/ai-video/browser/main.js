const { nowInSec, SkyWayAuthToken, SkyWayContext, SkyWayRoom, SkyWayStreamFactory, uuidV4 } =
  skyway_room;

// ▼▼▼ 書き換える設定 ▼▼▼
// SkyWay コンソールで発行したアプリケーションIDとシークレットキーを設定してください。
const APP_ID = '';
const SECRET_KEY = '';
// 参加する Room の名前です。検出機（detector/detector.py）の ROOM_NAME と同じ値にしてください。
const ROOM_NAME = 'ai-video-sample-room';
// ▲▲▲ ここまで ▲▲▲

// 検出機が Room に参加するときに設定する Member の metadata です。
// 検出機（detector/detector.py）の DETECTOR_METADATA と同じ値にしてください。
const DETECTOR_METADATA = 'detector';
// 検知結果の履歴を表示する件数
const MAX_LOG_ITEMS = 20;
// プロンプトを検出機に送り直す間隔（ミリ秒）
const PROMPT_SEND_INTERVAL_MS = 1000;

// 注意: 本来、トークンはサーバーで生成します。シークレットキーをブラウザのコードに書くのは、サンプルを手軽に試すための簡易的な方法です。
const token = new SkyWayAuthToken({
  jti: uuidV4(),
  iat: nowInSec(),
  exp: nowInSec() + 60 * 60,
  version: 3,
  scope: {
    appId: APP_ID,
    rooms: [
      {
        name: ROOM_NAME,
        methods: ['create'],
        member: {
          name: '*',
          methods: ['publish', 'subscribe'],
        },
      },
    ],
  },
}).encode(SECRET_KEY);

(async () => {
  const localVideo = document.getElementById('local-video');
  const status = document.getElementById('status');
  const promptPreset = document.getElementById('prompt-preset');
  const promptInput = document.getElementById('prompt');
  const joinButton = document.getElementById('join');
  const updatePromptButton = document.getElementById('update-prompt');
  const leaveButton = document.getElementById('leave');
  const result = document.getElementById('result');
  const log = document.getElementById('log');

  // 検知結果がまだないときに表示する文言（index.html に書かれているもの）
  const INITIAL_RESULT_TEXT = result.textContent;

  document.getElementById('room-name').textContent = ROOM_NAME;
  promptPreset.onchange = () => {
    if (promptPreset.value !== '') promptInput.value = promptPreset.value;
  };

  // 検出機から届いた検知結果を画面に表示する
  const showResult = ({ detected, message, prompt }) => {
    result.textContent = detected ? `⚠️ 検知しました: ${message}` : message;
    result.classList.toggle('detected', detected);

    // 履歴に 1 行追加する（例: 08:53:41 DETECTED メッセージ  # プロンプト）
    const addSpan = (line, className, text) => {
      const span = document.createElement('span');
      span.className = className;
      span.textContent = text;
      line.append(span);
    };
    const line = document.createElement('li');
    if (detected) line.classList.add('detected');
    addSpan(line, 'time', new Date().toLocaleTimeString('ja-JP', { hour12: false }));
    addSpan(line, 'level', detected ? 'DETECTED' : 'OK');
    addSpan(line, 'message', message);
    addSpan(line, 'prompt', `# ${prompt}`);
    // 新しい行を一番上に追加し、古い行は MAX_LOG_ITEMS 件を超えたら消す
    log.prepend(line);
    while (log.children.length > MAX_LOG_ITEMS) log.lastChild.remove();
  };

  // 1. カメラの映像を取得し、自分の映像を表示する
  let video;
  try {
    video = await SkyWayStreamFactory.createCameraVideoStream();
    video.attach(localVideo);
    await localVideo.play();
  } catch (error) {
    // カメラを使えないと映像を送信できないため、参加できないようにして原因を表示する
    console.error(error);
    joinButton.disabled = true;
    status.textContent = `カメラを取得できませんでした。カメラの使用を許可して、ページを再読み込みしてください: ${error.message}`;
    return;
  }

  joinButton.onclick = async () => {
    if (promptInput.value.trim() === '') return;
    joinButton.disabled = true;

    // 前回参加したときの検知結果が残っていれば、表示を消して最初の状態に戻す
    result.textContent = INITIAL_RESULT_TEXT;
    result.classList.remove('detected');
    log.replaceChildren();

    let context;
    let me;
    let promptTimer;

    // Room から退出して、もう一度参加できる状態に戻す
    const leave = async () => {
      leaveButton.disabled = true;
      updatePromptButton.disabled = true;
      clearInterval(promptTimer);
      try {
        // 退出すると、publish していた映像と DataStream は自動的に unpublish されます
        if (me) await me.leave();
      } catch (error) {
        console.error(error);
      }
      if (context) context.dispose();
      joinButton.disabled = false;
    };

    try {
      // 2. Room に参加する
      context = await SkyWayContext.Create(token);
      const room = await SkyWayRoom.FindOrCreate(context, {
        type: 'p2p',
        name: ROOM_NAME,
      });
      me = await room.join();

      // 3. DataStream を publish して、検知したい内容（プロンプト）を検出機に送信する
      const promptStream = await SkyWayStreamFactory.createDataStream();
      await me.publish(promptStream);
      let prompt = promptInput.value.trim();
      // DataStream のデータは、送信した時点で subscribe している相手にしか届きません。
      // 後から subscribe した検出機にも伝わるよう、同じプロンプトを一定の間隔で送り直します
      promptTimer = setInterval(() => promptStream.write(prompt), PROMPT_SEND_INTERVAL_MS);
      updatePromptButton.onclick = () => {
        if (promptInput.value.trim() === '') return;
        prompt = promptInput.value.trim();
        promptStream.write(prompt);
      };
      updatePromptButton.disabled = false;

      // 4. カメラの映像を publish して、検出機に送信する
      await me.publish(video);
      status.textContent = '映像を送信中';

      // 5. 検出機が publish した DataStream を subscribe して、検知結果を受信する
      const subscribeResult = async (publication) => {
        // 他のブラウザがプロンプトの送信に使う DataStream は対象にしません
        if (publication.publisher.metadata !== DETECTOR_METADATA) return;
        if (publication.contentType !== 'data') return;

        try {
          const { stream } = await me.subscribe(publication.id);
          stream.onData.add((data) => showResult(JSON.parse(data)));
          status.textContent = '映像を送信中 / 検出機と接続済み';
        } catch (error) {
          // 映像の送信は続けたまま、検知結果を受信できないことを表示する
          console.error(error);
          status.textContent = `映像を送信中 / 検知結果の受信に失敗しました: ${error.message}`;
        }
      };
      room.publications.forEach(subscribeResult);
      room.onStreamPublished.add((e) => subscribeResult(e.publication));
    } catch (error) {
      // 途中で失敗したら、参加できていた分を片付けて、もう一度参加できるようにする
      console.error(error);
      await leave();
      status.textContent = `参加に失敗しました: ${error.message}`;
      return;
    }

    // 6. 「退出」が押されたら Room から退出して、映像の送信を止める
    leaveButton.onclick = async () => {
      await leave();
      status.textContent = '未参加';
    };
    leaveButton.disabled = false;
  };
})();
