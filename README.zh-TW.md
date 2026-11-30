# 義工出勤

[English](README.md) · [授權](LICENSE) · [資安](SECURITY.md)

提供非營利組織、學校與社群免費自架的 Apache-2.0 義工出勤工具。
義工核對預載名冊並綁定 LINE，即可簽到或簽退。系統按秒儲存、計算月時數，
並標記跨日異常。繁中後台提供重複防護、補登稽核、試算表匯入與同範圍四表 Excel。

FastAPI 處理 Messaging API 簽章 webhook 和管理頁，SQLite 儲存名冊、
歷史服務組別、出勤與稽核。主要管理員使用密碼。
選用 LINE 官方登入後，名冊指定的 ★ 職務可唯讀單組，★★★★ 職務可唯讀四組。
任命不影響義工出勤預設組，解除任命會即時移除存取。
任命前請向本人核對已綁定的 LINE 帳號，名冊綁定本身不能證明身分。
變更或解除綁定會撤銷任命並留下稽核。再次任命前請重新核對。
升級時，既有未綁定 LINE 的任命會撤銷並留下稽核。

![以合成義工展示的繁中出勤查詢](docs/preview/attendance.png)

## 在本機試用

使用 Python 3.12–3.14、SQLite 和 pip，從解壓後的原始碼目錄執行：

```sh
python -m venv .venv
# macOS/Linux
. .venv/bin/activate
# Windows PowerShell 請改用：.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
python -m pip check
python -m pytest -q
python -m demo --sample
```

開啟 `http://127.0.0.1:8093/admin`，以終端顯示的臨時帳密登入。
省略 `--sample` 可從空名冊開始。示範只監聽本機，使用 HTTP Basic 與
臨時資料庫，無 LINE 呼叫，不可對外上線。測試覆蓋正式 HTTPS 表單、
簽章 webhook、模擬 OAuth、匯入、職務、報表與還原。
詳見[驗證說明](VALIDATION.md)。

## 自架

1. 使用獨立、非 root 的服務使用者，在虛擬環境安裝 `requirements.txt`。
   私有資料和憑證放在原始碼目錄外。憑證目錄與檔案僅供服務使用者存取
   （POSIX 0700/0600 或等效 ACL）。
2. 複製[設定範例](deploy/settings.env.example)到原始碼目錄外。
   設定小寫 HTTPS DNS origin、絕對資料庫路徑、時區、組名、辨識欄名、
   職務名、組織及實際隱私聯絡與保留政策。辨識欄名不改數字規則或資料庫鍵。
   組名用於空資料庫，既有組名請在後台修改。
3. 自行建立 Messaging API channel 及專用官方帳號，登錄
   `https://YOUR-HOST/webhook`、開啟 Webhook。若只需程式回覆，關閉官方帳號
   自動回覆。設定相符 Basic ID。憑證目錄建立 UTF-8 檔案
   `line-channel-secret`、`line-access-token`、`admin-user`、`admin-password`。
   請採用獨立隨機密碼，至少 16 字元含英文字母及數字。
4. 如需 LINE 網頁登入，建立與 Messaging API 在**同一 Provider** 的 LINE
   Login v2.1 Web channel，針對預定使用者發布並精確登錄
   `https://YOUR-HOST/admin/line/callback`。兩個獨立登入憑證檔放在
   `line-login/channel-id`、`line-login/channel-secret`。
   不需要此功能時省略子目錄。掃碼和手機授權由 LINE 官方提供。
5. 載入私有設定，於 HTTPS 反向代理後以一個 worker 運行。用程序管理器
   維護服務，保護本機連接埠。由代理覆寫來源與協定 header、設定請求上限，
   並關閉可能記錄 OAuth query 的請求日誌和追蹤。參考[代理範例](deploy/nginx.example.conf)。

```sh
. /path/to/private-settings.env
python -m uvicorn sva.production:build --factory --host 127.0.0.1 --port 8093 \
  --http h11 --workers 1 --proxy-headers --forwarded-allow-ips 127.0.0.1 --no-access-log
```

檢查 `/privacy` 及 LINE Console 的 webhook 驗證。營運前以獲准的合成職務
測試簽到簽退及啟用的真人 LINE 登入。組長不共用管理員密碼。
重啟服務會結束網頁工作階段。

### Rich Menu

以 `python -m tools.menu_image /path/to/menu.png` 生成原創範例，
或自備有授權的 2500×843 PNG，容量不超過 1 MiB。
左右箭頭對應簽到簽退，下方時鐘對應本月時數，請在使用說明標明功能。
工具先驗證帳號、webhook 與選單，再發布三個 postback。
發布時指定新的私有狀態檔，供還原先前選單。操作者須管理目標帳號。

```sh
python -m deploy.menu verify /path/to/private-menu-state
python -m deploy.menu publish /path/to/private-menu-state --image /path/to/menu.png
python -m deploy.menu restore /path/to/private-menu-state
```

### 日常作業及還原

在**義工名冊**下載範本或貼上同樣三欄，選組、預覽逐列結果並確認寫入。
義工以一則訊息送出三個值，各用空格分隔。單組自動為預設，
多組須自行選預設。**出勤查詢**可按日期／月份、組別、姓名與狀態過濾，
並匯出相同範圍。**異常與補登**負責稽核調整，**統計報表**提供摘要。

定期加密備份並限制存取。以下兩個目的路徑須是原始碼目錄外的新檔。
先還原至獨立位置驗證，再考慮替換正式資料庫。

```sh
umask 077
python -m deploy.backup /private/data.sqlite /private/backup.sqlite /private/restore-check.sqlite
```

更新前對新版本鎖定清單跑 `pip-audit`，以獨立環境測試並從備份副本演練遷移。
記錄基準數目、驗證完整性，切換前暫停寫入。保留前版程式和遷移前備份。
若升級後已有新寫入，回退前先保存新資料並對帳。
由部署者確認及執行資料與備份到期政策，程式沒有自動破壞性清理。

## 限制及支援

v1 固定四組、每組至多一位組長及一位全組唯讀角色。
身分依預載姓名與兩個數字欄位核對，無自助註冊。
使用單一 SQLite worker 與記憶體網頁工作階段，無薪資、通用 HR 或高可用架構。
部署者負責 LINE 平台配額與可能費用，以及主機與 TLS。
軟體可免費自架，支援不含代部署、無限訊息或 SLA。
本專案獨立於 LINE。

原始碼及原創示範素材採 Apache-2.0，見 [NOTICE](NOTICE)、
[第三方清單](THIRD_PARTY.md)。敏感問題請依 [SECURITY.md](SECURITY.md) 私下通報。
