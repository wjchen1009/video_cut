# video_cut：桌球對打自動剪輯

自動找出桌球比賽影片中的每一分（對打），只保留對打片段並輸出剪輯版與時間碼清單。
剪輯規則見 [`table-tennis-rally-editing-rules.md`](table-tennis-rally-editing-rules.md)，
程式規格見 [`windows-auto-rally-editor-spec.md`](windows-auto-rally-editor-spec.md)，
開發進度見 [`development-progress.md`](development-progress.md)。

## 需求
- Python 3.10 以上
- ffmpeg / ffprobe（加入 PATH，或用環境變數 `FFMPEG_DIR` 指定所在資料夾）
- `pip install -r requirements.txt`

## 使用方式（第 1 階段，指令版）
```
python -m rally_editor info <影片檔> [<影片檔> ...] [--json]
```
印出影片長度、解析度、影格率、旋轉角度、色彩範圍、有無聲音（靜音音軌視為無聲音）。

```
python -m rally_editor cut <影片檔> -o <輸出.mp4> -s "5-12.5,00:20-00:31.2"
python -m rally_editor cut <影片檔> -o <輸出.mp4> -f 區間.txt   # 每行一段「開始-結束」，# 後為註解
```
依時間區間剪出影片：每段分開編碼（H.264，CRF 18，可用 `--crf`、`--preset` 調整）再接起來，硬切，保留解析度、聲音與色彩範圍。
區間會自動排序、合併重疊。完成後在輸出檔旁產生時間碼清單（加 `--no-list` 可不產生）：
- `<輸出>_時間碼.csv`：可用 Excel 開啟，含原影片與剪輯版時間（時間碼與秒數）、結束判斷（情況 A／B）、得分方、信心、重發球、需檢查、備註。
- `<輸出>_時間碼.txt`：易讀版，最後列出需要檢查的段落。

### 球桌標定（每個拍攝角度一次）
```
python -m rally_editor frame <影片檔> -t 5 -o 參考.png          # 帶座標格線的畫面，用來讀座標
python -m rally_editor calib <影片檔> -o 場地.json --table "左上 右上 右下 左下" [--umpire x,y,寬,高] [--scoreboard x,y,寬,高]
python -m rally_editor frame <影片檔> -c 場地.json -o 檢查.png   # 畫出已標定的球桌與框
```
- 座標是轉正後畫面的像素（左上角為 0,0）。球桌四個角依畫面位置順時針輸入，例如 `--table "657,534 941,488 1152,662 922,764"`。
- `calib` 會檢查角的順序與形狀，並在標定檔旁產生 `_預覽.png`，確認綠框貼齊球桌即可。
- 同角度、不同解析度的影片可共用標定檔，程式會依比例換算。範例：`calibrations/IMG_0453.json`。
- `calib` 也會存一張 `_參考畫面.jpg`（鏡頭追蹤用，請和標定檔放在一起，不要刪除）。
- 鏡頭很低（桌面在畫面上很扁）時，加 `--zones "多邊形1 | 多邊形2"` 畫出兩端選手的活動區域（畫面座標，例如 `"820,500 1330,500 1330,1126 820,1126 | 1340,450 1860,450 1860,800 1340,800"`），程式會改用區域判斷誰是選手、在哪一端。範例：`calibrations/Test.json`。
- 球桌長邊預設依畫面長度自動判斷，判斷錯時加 `--long-side top`（左上→右上是長邊）或 `--long-side left`。

### 擊球聲偵測
```
python -m rally_editor hits <影片檔> [-s 開始] [-e 結束] [-o 擊球聲.csv] [--threshold 8] [--highpass 1500]
```
高通濾波後找出比背景突然大聲的短促聲音，輸出候選時間點（含音量、高出背景多少 dB）。
只看聲音分不出是不是主球桌，隔壁桌的聲音也會被找到，之後會配合選手狀態過濾。

### 姿勢偵測
```
python -m rally_editor pose <影片檔> [-s 開始] [-e 結束] [--fps 5] [--preview 骨架.png --preview-time 5]
```
先找出畫面中的人（EfficientDet-Lite2），再對每個人裁切後跑 MediaPipe Pose，得到 33 個關節點。
模型第一次使用時自動下載到 `models/`（可用環境變數 `RALLY_MODEL_DIR` 改位置）。
加 `-c 標定檔`：只保留主球桌附近的人（`--max-players`，單打 2、雙打 4），也只對他們跑姿勢，速度快很多。
有參考畫面時會自動做**鏡頭追蹤**：每格比對參考畫面算出鏡頭移動，球桌、裁判框、計分板框跟著移（`--no-tracking` 關閉）。
結果以 60 秒為一塊快取在本機（Windows：`%LOCALAPPDATA%\rally_editor\cache`，可用 `--cache-dir` 改），重跑或中斷後接續只算沒算過的部分。

### 選手狀態判斷
```
python -m rally_editor states <影片檔> -c 標定檔 [-s 開始] [-e 結束] [--max-players 4] [-o 狀態.csv]
```
依姿勢（膝蓋彎曲、上身前傾、是否在撿東西、動作量）判斷每一格是 對打（R）／發球準備（S）／空檔（.），印出文字時間軸。
姿勢結果沿用 `pose` 的快取。

### 自動剪輯（找出每一分並精修起訖點）
```
python -m rally_editor rallies <影片檔> -c 標定檔 [--max-players 4] [--cut 剪輯版.mp4] [--no-audio]
```
1. 把逐格狀態整理成每一分的範圍（1 秒內的空檔補起來、短於 1 秒的片段去掉）。
2. 精修：在姿勢判斷的結束前 1 秒內找最後一聲擊球 = 最後一拍；拋球取「姿勢」與「發球聲」中較早的。
3. 套用規則：拋球前 1 秒開始（開始點寧早勿晚）。結束：
   - 情況 A：鏡頭固定且標定了裁判／計分板框時，偵測裁判舉手、翻牌的動作，動作後 1.5 秒結束。
   - 情況 B：其他情況，最後一拍後 1 秒結束（最後一拍會去掉打完後零星的落地、撿球聲）。
   - `--no-events` 可關閉情況 A。
4. 每一分標示信心：🟢 有把握、🟡 不太確定、🔴 可能有問題，並列出原因（例如可能是重發、沒有聲音、發球時間不一致）。
加 `--cut` 直接輸出剪輯版與時間碼清單；🔴 會列在「需要檢查的段落」，🟡 列在「不太確定的段落」。

### 專案檔（分析一次，之後直接輸出）
`rallies --cut` 會同時存 `<名稱>_專案.json`（或用 `--project 專案.json` 只存不剪）。專案檔是一般文字檔，可以修改：
- `"keep": false`：不輸出這一分
- `"clip_start"`／`"clip_end"`：調整剪輯範圍（原影片秒數），改過請把 `"edited"` 設為 `true`
- `"winner"`、`"is_let"`、`"note"`：會帶到時間碼清單

```
python -m rally_editor export 專案.json -o 剪輯版.mp4 [--video 原影片新位置]
```
只依專案檔剪輯，不重新分析（幾秒鐘就完成）。原影片搬家時用 `--video` 指定新位置。

### 視窗介面（第 2 階段原型）
```
python -m rally_editor gui 專案.json
```
大預覽畫面＋段落清單＋時間軸（整場總覽、目前段落放大含聲音波形）。逐段決定保留／剪除、微調起訖點，每次修改自動存回專案檔，最後「合併輸出」用原影片輸出。
第一次開啟會在背景產生預覽用影片（720p、拖動順暢）。截圖：`docs/介面原型_*.jpg`。

| 按鍵 | 功能 |
|---|---|
| 空白 | 播放／暫停 |
| Enter／Delete | 保留／剪除，並跳到下一段 |
| ← →（Shift 加大） | 移動起點或終點 0.25 秒（1 秒） |
| Tab | 切換調整起點／終點 |
| I／O | 把起點／終點設在目前播放位置 |
| N | 在目前位置新增一段（補漏掉的球） |
| J／L（或 Ctrl+← →） | 播放位置往回／往前跳 1、3、5 或 10 秒（工具列選單選擇） |
| 1、3、5、0 | 把跳轉秒數設成 1、3、5、10 秒 |
| PageUp／PageDown | 上一段／下一段（勾選「只看有問題的」會跳過 🟢） |
| Q | 快速檢查（開頭、結尾各 2 秒） |
| Ctrl+Z／Ctrl+S／Ctrl+E | 復原／儲存／合併輸出 |

### 匯入其他 AI 的判斷（建議流程）
寫死的規則很難應付所有拍攝情況，所以也可以讓能看影片的 AI（例如 Gemini）判斷每一分的時間，再匯入微調：
1. 提示詞與格式：`docs/AI判斷提示詞.md`（固定 CSV：`point,serve_toss,last_hit,umpire_or_scoreboard,winner,confidence,note`）。
2. 視窗介面「匯入 AI 時間清單…」貼上回覆；或指令 `python -m rally_editor import 影片 清單.csv`。
3. 程式依剪輯規則換算剪輯範圍（拋球前 1 秒～裁判／計分板後 1.5 秒或最後一拍後 1 秒），AI 的 high／medium／low 對應 🟢🟡🔴。

### 檢查用影片
```
python -m rally_editor review 專案.json -o 檢查用.mp4
```
720p、檔案小，畫面左上角標出「第幾分、原影片時間、情況 A／B」，底色表示信心（綠／橘／紅），方便快速看過整場、指出哪一分有問題。

### 評估（和參考答案比對）
```
python -m rally_editor evaluate 專案.json [--output-video 剪輯版.mp4] [--reference reference/影片.json] [--save 報告.txt]
```
把專案檔和參考答案（`reference/<影片名稱>.json`，來自規格第 11 節）比對，列出每一分的開始／結束誤差，
並檢查第 1 階段驗收標準：不漏分、不多分、多數起訖點在 ±0.5 秒內且都不超過 ±1 秒、誤差大的分有標 🟡／🔴、
（有給剪輯版時）畫質與原影片一致。合格時結束碼 0，不合格 2。

## 資料夾結構
```
rally_editor/        程式本體
  cli.py             指令入口與子指令
  video_info.py      讀取影片資訊（ffprobe）
  cutter.py          剪接輸出（逐段編碼＋concat）
  timecodes.py       時間碼清單（CSV、文字檔）
  calibration.py     球桌標定檔（JSON）與參考畫面
  audio.py           擊球聲偵測
  pose.py            姿勢偵測與快取
  players.py         選手篩選（球桌座標換算）
  tracking.py        鏡頭追蹤
  states.py          選手狀態判斷
  rallies.py         切出對打區間
  refine.py          精修起訖點、套用剪輯規則
  confidence.py      信心分數
  project.py         專案檔（存檔、讀取、輸出）
  evaluate.py        評估（與參考答案比對）
  motion.py          選手區域動作量（補救找不到人的情況）
  events.py          裁判／計分板動作偵測（情況 A）
  judge.py           實驗：證據加分＋前後文判斷
  review.py          檢查用影片
  importer.py        匯入 AI／人工時間清單
  pipeline.py        完整自動分析流程（指令與視窗共用）
  gui/               視窗介面（app.py 主視窗、timeline.py 時間軸、media.py 預覽用影片與波形）
docs/                介面截圖
reference/           測試影片的參考答案（JSON）；results/ 是第 1 階段驗收的評估報告
calibrations/        測試影片的標定檔
  ffmpeg_tools.py    尋找 ffmpeg / ffprobe
```
