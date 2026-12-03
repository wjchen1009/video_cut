# 開發進度清單

依照 [`windows-auto-rally-editor-spec.md`](windows-auto-rally-editor-spec.md) 開發。目前進行：**第 1 階段（核心判斷，指令版）**。

## 每個對話的做法（給 Claude）
使用者的使用額度有限，請嚴格遵守：
1. **一個對話只做一個任務**：找到下面第一個還沒打勾的任務，只做那一個。做完就停，不要接著做下一個。
2. **盡量省額度**：
   - 測試時只截影片 10～20 秒的片段，不要跑完整影片。
   - 盡量用文字或數字檢查結果，非必要不要看截圖。
   - 不要一次讀大量檔案，只讀這個任務需要的。
3. **完成後**：
   - 在這份清單把任務打勾，並在「工作紀錄」簡短記下做了什麼、測試結果、注意事項。
   - commit 並推到 `master`。
   - 用繁體中文向使用者回報：做完了什麼、結果如何、下一個任務是什麼。內容簡短。
4. **版本與 tag**：完成任務 N 後，把 `rally_editor/__init__.py` 的 `__version__` 改成 `0.N.0`，在 `CHANGELOG.md` 加一筆，commit 推到 `master`。這個環境**不能推 tag**（403），所以改成在回報裡附上 GitHub「新增 Release」的預填連結，讓使用者自己按 Publish：
   `https://github.com/wjchen1009/video_cut/releases/new?tag=v0.N.0&target=<完整 commit SHA>&title=<標題>&body=<說明>`（參數用 URL 編碼，例如 Python `urllib.parse.urlencode`；說明內容同 CHANGELOG）。修正錯誤用 `0.N.1`、`0.N.2`…。
5. **額度不夠或做不完時**：把做到一半的內容和進度記在「工作紀錄」，commit 並推上去，下次接著做。
6. 需要使用者決定的事情，用繁體中文簡短提問。

## 測試影片
放在使用者的 Google Drive「桌球影片剪輯測試」資料夾，已設成知道連結的人都能檢視。下載方式：

```
curl -sSL -o <檔名> "https://drive.usercontent.google.com/download?id=<檔案ID>&export=download&confirm=t"
```

| 檔名 | 檔案 ID | 說明 |
|---|---|---|
| IMG_0453.mov | `1mwbBSTHlvfpotpKkDq7c-y9sZGVuD5Ry` | 雙打，高處斜角，有聲音，約 60 秒 |
| IMG_0457.mov | `1ILeMwG6XCTjvgMkZFXUD0fvho2Net2Tz` | 雙打，同角度，有聲音，約 60 秒 |
| Test.mp4 | `13UZ6wBqrPmwzpeQBgPAq7QL3142JEi6R` | 單打，側面，無聲音，60fps，約 42 秒，有旋轉資訊 |
| IMG_7785.MOV | `1oHLHZgPoi7OCY92pFuCZTEdZhxwHcDUL` | 單打，整場比賽，約 2.4 GB（長影片測試用，平常只截小段） |
| IMG_7786.MOV | `1Ha-J1WQr35LC8ItGnxR_wjFeZ2z7xHqq` | 單打，整場比賽，約 1.3 GB（長影片測試用，平常只截小段） |

影片不要 commit 進 repo，下載到暫存資料夾使用。參考答案見規格第 11 節。

## 已知經驗
- 一次用 ffmpeg filter 處理多段 2436×1126 60fps 影片會記憶體不足被中斷。輸出時要**一段一段編碼再用 concat 接起來**。
- Test.mp4 是 yuvj420p（全範圍色彩），輸出要保留 full range。
- 只靠聲音判斷會被隔壁桌誤導（IMG_0453 的 40–43 秒）。

## 任務清單（第 1 階段）
- [x] 1. 建立專案架構：資料夾結構、`requirements.txt`、簡短 README、指令入口程式；能讀取影片並印出基本資訊（長度、解析度、影格率、旋轉、有無聲音）。
- [x] 2. 剪接輸出：輸入多段時間區間，一段一段編碼後接起來，硬切、維持畫質與色彩範圍。用短片段測試。
- [x] 3. 時間碼清單輸出：CSV 與易讀文字檔，包含原影片與剪輯版時間。
- [x] 4. 球桌標定設定檔：定義四個角的設定格式（JSON），能存取；能輸出一張參考畫面方便使用者看座標。
- [x] 5. 聲音分析：偵測擊球聲，輸出時間點清單。用 IMG_0453 一小段測試。
- [x] 6. 姿勢偵測：安裝開源姿勢模型，對少量畫面跑出人物關節點；結果存成快取檔，之後重複使用。
- [ ] 7. 選手篩選：依球桌標定，只保留主球桌附近的人。
- [ ] 8. 選手狀態判斷：對打姿勢、發球準備、空檔。
- [ ] 9. 切出對打區間：依選手狀態找出每一分的大致範圍。
- [ ] 10. 精修起訖點：用聲音和姿勢找拋球時間與最後一拍，套用剪輯規則的秒數。
- [ ] 11. 信心分數：每一分標示 🟢🟡🔴 與原因。
- [ ] 12. 專案檔：分析結果存成 JSON，可重新讀取並直接輸出。
- [ ] 13. 評估腳本：與規格第 11 節參考答案比對，列出每一分的誤差。
- [ ] 14. 調整參數：用 3 支測試影片調整，達到規格第 12 節的驗收標準（可能需要多個對話）。

## 工作紀錄
（每完成一個任務，在這裡新增一筆）

### 任務 1（完成）
- 建立 `rally_editor/` 套件（`cli.py`、`video_info.py`、`ffmpeg_tools.py`）、`requirements.txt`（目前只用標準函式庫）、`README.md`、`.gitignore`（排除影片檔）。
- 指令：`python -m rally_editor info <影片> [--json]`。
- 測試結果：IMG_0453.mov → 60.188 秒、1920×1080、29.973 fps、旋轉 0°、有聲音；Test.mp4 → 41.665 秒、編碼 1126×2436（顯示 2436×1126）、59.561 fps（平均，r_frame_rate 為 60）、旋轉 270°（順時針）、yuvj420p 全範圍、聲音：無。
- 注意：Test.mp4 其實**有 aac 音軌但全靜音**（-91 dB），所以「有無聲音」用 volumedetect 判斷（最大音量 < -80 dB 視為無聲音）。`audio_track` 欄位記錄是否有音軌。
- 旋轉角度統一用「順時針」表示（ffprobe display matrix 的 rotation 是逆時針，已轉換）。ffmpeg 解碼時預設會自動旋轉。
- Test.mp4 是螢幕錄影，影格率可能不固定（平均 59.56），之後取時間要用時間戳，不要用「格數 ÷ 60」。

### 任務 2（完成）
- 新增 `rally_editor/cutter.py` 與指令 `python -m rally_editor cut <影片> -o <輸出.mp4> -s "開始-結束,..."`（或 `-f 區間檔`）。時間可寫秒數或 `mm:ss.ms`。
- 做法：每段用 `-ss/-t` 精準定位、libx264（CRF 18）＋ AAC 192k 分開編碼，再用 concat demuxer `-c copy` 接起來。區間自動排序、合併重疊、裁到影片長度內。
- 色彩：全範圍影片輸出 `yuvj420p` ＋ `color_range=pc`，並複製色彩空間標記。旋轉影片解碼時自動轉正，輸出旋轉為 0°。
- 測試：Test.mp4 三段（含重疊合併）→ 2436×1126、yuvj420p 全範圍，亮度最小值／最大值仍是 0／255（色彩範圍沒被壓縮）；IMG_0453 兩段 → 1920×1080、有聲音。每段約 1～3 秒編碼完成（veryfast）。
- 注意：每段編碼後會比區間長一點（數十毫秒，聲音封包對齊造成），所以 `cut_video()` 回傳 `CutClip`，剪輯版時間是用**每段實際長度**累加的，與輸出檔長度一致（10.902 vs 10.901 秒）。任務 3 的時間碼清單請直接用這個結果。
- Test.mp4 是不固定影格率，輸出也保留原時間戳（沒有強制轉成固定影格率）。

### 任務 3（完成，v0.3.0）
- 新增 `rally_editor/timecodes.py`：`ClipRecord`（包住 `CutClip`，加上結束判斷 A／B、得分方、信心、重發球、需檢查、備註）、`write_csv()`、`write_text()`、`format_time()`。
- `cut` 指令完成後自動在輸出檔旁產生 `<輸出>_時間碼.csv` 與 `<輸出>_時間碼.txt`（`--no-list` 可關閉）。檔案用 UTF-8 BOM，Windows Excel／記事本開啟中文不會亂碼。
- 測試：IMG_0453 三段 → CSV／文字檔時間與輸出檔長度一致；另用假資料測試情況 A／B、信心、重發球、需檢查的顯示。
- 修正：舊的時間格式在 59.9996 秒會顯示成 `00:00:60.000`，改成先四捨五入到毫秒；CSV 的秒數欄位用同樣的四捨五入，和時間碼一致。
- 之後的任務（切出每一分、信心分數）只要填 `ClipRecord` 的欄位，清單就會自動帶出。

### 任務 4（完成，v0.4.0）
- 新增 `rally_editor/calibration.py`：`Calibration`（顯示畫面大小、球桌四角＝左上／右上／右下／左下順時針、選填裁判框與計分板框、備註）、`save_calibration()`／`load_calibration()`、`scaled_to()`（換解析度）、`contains(x, y, margin)`（點是否在球桌內，可往外擴，給任務 7 用）、`extract_frame()`、`render_reference()`。
- 指令：`frame`（座標格線參考畫面，可加 `-c` 畫出標定）、`calib`（建立標定檔並輸出 `_預覽.png`）。
- 座標一律是**轉正後的顯示畫面**像素（ffmpeg 取畫面時已自動旋轉，Test.mp4 為 2436×1126）。
- 檢查：角數必須 4、在畫面內、凸四邊形且順時針；錯誤時有中文訊息。
- 已建立 `calibrations/IMG_0453.json`（IMG_0457 同角度，可共用，使用前建議用 `frame -c` 確認一次）：球桌 657,534／941,488／1152,662／922,764，裁判 300,500,180,260，計分板 280,580,120,85。預覽圖確認綠框貼齊球桌。
- 尚未建立 Test.mp4、IMG_7785／7786 的標定檔（需要時用 `frame` 看座標再 `calib`）。
- 新增相依套件 Pillow（requirements.txt）。

### 任務 5（完成，v0.5.0）
- 新增 `rally_editor/audio.py`：`detect_hits(video, start, end, HitSettings)` → `Hit(time, level_db, prominence)`；`write_hits_csv()`。指令 `hits`。
- 做法：ffmpeg 兩次 1500 Hz 高通 → 單聲道 32 kHz → 分塊讀取（約 10 秒一塊），每 5 毫秒算 RMS 音量（dB）→ 減去前後 0.5 秒的中位數背景 → 局部最大值且高出背景 ≥ 8 dB、音量 ≥ -55 dB → 相距 < 0.08 秒只留較大聲的。
- 只用 numpy（環境沒有 scipy）。記憶體只存每格音量，40 分鐘影片約 48 萬格。
- 測試 IMG_0453（整支 60 秒，0.6 秒跑完）：173 個候選，其中 64 個落在 5 分的對打區間內。各分「最後一拍附近的最後一個聲音」：8.42／16.05／24.69／38.59／52.96，對參考答案 8.25／16.0／24.5／38.5／52.75 差 0.05～0.21 秒。各分第一個聲音：4.68／14.21／21.93／33.48／49.42。
- 門檻原本 10 dB 會漏掉第 5 分的發球聲（49.4 秒），改成 8 dB；寧可多抓，之後用選手狀態過濾。
- 注意：兩分之間（例如 9～12 秒）和隔壁桌干擾（40～43 秒）也有很多候選聲音，**聲音本身分不出主球桌**，任務 9／10 必須配合選手狀態才採用（規格 4.3）。
- Test.mp4 是靜音軌，偵測結果 0 個，正常；該影片只能靠畫面判斷。

### 任務 6（完成，v0.6.0）
- 安裝 mediapipe（測試環境裝到 1.2.3；Python 3.13 可用）。**Linux 容器另外要 `apt-get install -y libegl1 libgles2`**，否則載入失敗；Windows 不需要。
- 只用 MediaPipe Pose 跑整個廣角畫面時，IMG_0453 只抓到近端 2 人、遠端選手全漏。改成**兩段式**：ObjectDetector（EfficientDet-Lite2，只找 person，信心 ≥ 0.3）找人 → 每個人以框的長邊 ×1.3 裁正方形 → PoseLandmarker（pose_full）。Lite0 會漏掉一位近端選手，所以用 Lite2。
- 新增 `rally_editor/pose.py`：`PoseSettings`、`PoseDetector`、`analyze_poses(video, start, end, settings, cache_dir)` → `FramePoses(time, people=[Person(box, score, landmarks(33,3) 或 None)])`、`draw_poses()`。指令 `pose`（可加 `--preview` 畫骨架）。
- 模型自動下載到 `models/`（已加入 .gitignore；環境變數 `RALLY_MODEL_DIR` 可改）。快取預設在 `%LOCALAPPDATA%\rally_editor\cache`（不要放在雲端硬碟資料夾）。
- 快取：每 60 秒一個 `block_xxxxx.npz`，取樣時間固定在「區塊開頭 + k/fps」，只算缺少的格點並合併；設定改變（fps、模型等）會用不同的快取資料夾。測試：4–6 秒（5.5 秒）→ 5–7 秒只算缺的 5 格（3.0 秒）→ 4–7 秒全讀快取（0.1 秒）；跨 60 秒區塊邊界正常。
- 重疊的人：裁切畫面裡有兩個人時，骨架可能套到另一人身上。加了檢查：可見關節點至少 70% 要在自己的框（往外擴 15%）內，否則 landmarks = None。
- 品質（IMG_0453 5 秒，預覽圖目視）：主桌 4 位選手都被找到，3～4 位有骨架；**主桌裁判（坐著、被計分板擋住）姿勢偵測失敗**，任務 8 判斷裁判手勢時可能要另外處理（例如裁判框放大後用 pose_heavy，或改看裁判框內的動作量）。
- **速度是隱憂**：容器 CPU 上每格約 0.4～0.5 秒（每格約 10 人都跑姿勢）。5 fps 時 40 分鐘影片要 1 小時以上。任務 7 應該在「找人」之後先依球桌位置篩選，只對主桌附近的人跑姿勢，並考慮降低取樣率。
