# NuGet 離線掃描與適用性判定

這份流程回答兩個不同的問題：OSV 掃到了什麼？其中哪些命中只指向編譯用的參考組件，而非這次測試主機與映像使用的受影響套件？**適用性判定不能改寫原始掃描結果。**

| 驗收軌 | 何時停止放行 |
| --- | --- |
| 原始掃描 | 個別保留兩次掃描的退出碼。任何非零都記為失敗；追蹤檔掃描必須成功。只有產物掃描因已知命中而退出 1，才可在保留失敗的前提下繼續複核。 |
| 適用性與回歸 | 必須具備完整的原始輸入與獨立釘選的摘要。未知命中、資料缺漏、工具錯誤、版本不明或未達修補門檻都會阻塞。分類通過也不能取代回歸測試與獨立稽核。 |

## 建立同一提交的證據集

使用 Python 3.11 以上、Git、`global.json` 指定的穩定 .NET SDK、受信任的本機 Docker 引擎與事先準備好的 OSV 掃描器映像及離線資料庫。掃描器以完整映像摘要固定，不能只記標籤。採集器 `capture_evidence.py` 與稽核器 `audit_refactor.py` 是外部 TeamWork 工具，不是專案執行期的一部分。未備妥等價的採證環境時，不可用手填 JSON 替代。

以下以 POSIX shell 表示。從儲存庫外的新空目錄開始；`B` 指向本輪證據根目錄，`SHA` 為已獨立核對的 40 位小寫提交 SHA。`SDK` 指向含 `dotnet`、`sdk`、`shared` 的目錄，`DB` 指向含 `osv-scalibr` 的目錄，`CAP` 指向本輪原始掃描的採集目錄。這些變數使用本機實際位置，不把路徑、日誌或憑證提交至版本庫。

```text
B/
  repo/                     同一 SHA 的乾淨建置副本，保留 .git、obj 與 bin
  src/                      只有同版 Git 追蹤檔，無 .git 或建置產物
  deps/                     每個專案一份「專案名稱.deps.json」，平放
  traces/                   各程序獨立的測試主機追蹤
  raw/                      osv-source 與 osv-nuget 各有 .json、.stderr、.meta.json
  manifests/                index.json、images.json、decision.json（採證後產生）
CAP/                        osv-version、osv-db-check、osv-source、osv-nuget 各有 .json 與 .log
DB/osv-scalibr/             npm、NuGet、GitHub Actions 三個子目錄各有 all.zip
```

在 `repo` 簽出指定提交，確認工作樹乾淨。下例假設 `B`、`SDK`、`DB`、`TW`、`TOOLS`（外部採集器目錄）與 `SOCKET`（本機 Docker Unix socket）均已設定為可從任意目錄解析的實際位置。`NUGET_CONFIG` 必須指向已核對的 NuGet 設定檔，清除繼承來源後只列明確的本機離線來源；確認備妥所有必要版本，包含 `Microsoft.NET.ILLink.Tasks`，缺件時停止而非回退至網路來源。`TW` 必須是本輪專用的驗收工作區。不要把證據或快取放進快照。使用本輪專用的測試資源，不連線到共用或正式服務。

```sh
set -eu
umask 077
: "${B:?}" "${SDK:?}" "${DB:?}" "${SHA:?}" "${TW:?}" "${TOOLS:?}" "${SOCKET:?}"
: "${NUGET_CONFIG:?}"
cd "$B/repo"
test -r "$NUGET_CONFIG"
test "$(git rev-parse HEAD)" = "$SHA"
test -z "$(git status --porcelain)"
APP="$B/repo/.github/scripts/nuget_applicability"
OUT="$B/manifests"
TRACES="$B/traces"
export SNAPSHOT="$B/src" DEPS="$B/deps" RAW="$B/raw"
mkdir "$SNAPSHOT" "$DEPS" "$TRACES" "$RAW" "$OUT"
git archive --format=tar --output="$B/source.tar" "$SHA"
tar -xf "$B/source.tar" -C "$SNAPSHOT"
export DOTNET_ROOT="$SDK" PATH="$SDK:$PATH"
dotnet --version
dotnet restore VMTO.sln --configfile "$NUGET_CONFIG"
dotnet build VMTO.sln --no-restore -warnaserror
DOTNET_HOST_TRACE=1 DOTNET_HOST_TRACEFILE="$TRACES" \
  dotnet test VMTO.sln --no-build --verbosity normal
```

逐步留存上述執行紀錄。先備妥離線還原來源，核對 `dotnet --version` 與 `global.json`（本版 SDK `10.0.405`），不能只靠 `rollForward` 推測。`DOTNET_HOST_TRACEFILE` 在此指向預先建立的**空目錄**，由主機分程序產生 `dotnet.<pid>.log`。找出唯一啟動整合測試 `testhost.dll` 的追蹤；若合併、截斷或只有外層 CLI 記錄，停止並重新採證。

```sh
TRACE=$(python3 -I - "$TRACES" <<'PY'
import pathlib, re, sys
files = [p for p in pathlib.Path(sys.argv[1]).glob('dotnet.*.log')
         if re.search(r'^Launch host: .*VMTO\.IntegrationTests/.*/testhost\.dll,',
                      p.read_text(encoding='utf-8'), re.M)]
if len(files) != 1:
    raise SystemExit('整合測試主機追蹤必須恰好一份')
print(files[0])
PY
)
python3 -I - "$SNAPSHOT" "$DEPS" <<'PY'
import pathlib, sys
src, deps = map(pathlib.Path, sys.argv[1:])
for project in sorted(src.rglob('*.csproj')):
    work = project.relative_to(src).parent
    name = project.stem + '.deps.json'
    original = work / 'bin' / 'Debug' / 'net10.0' / name
    if not (work / 'obj' / 'project.assets.json').is_file() or original.is_symlink():
        raise SystemExit(f'缺少還原紀錄或產物不符：{project.name}')
    with (deps / name).open('xb') as dest:
        dest.write(original.read_bytes())
PY
```

當前基線有 13 個專案；以追蹤檔逐一核對，不靠總數猜測完整性。不要混入相依專案的副本或其他建置的檔案。若用 Release，建置、測試、複製及下方 `--configuration` 必須一致。

## 第一軌：保留原始掃描

`scan.py` 使用已釘選的 OSV-Scanner v2.8.1 映像，禁止自動拉取。先獨立核對映像來源及本機可用性、三份資料庫的來源、日期和 SHA-256。`db-check` 會檢查 ZIP 結構與 CRC、列印摘要，但不能證實來源可信。`DB`、`RAW` 與各輸入目錄不可重疊。兩次掃描均以唯讀掛載、斷網容器執行 `scan source --offline -r --format json --all-packages .`。離線模式不含 GitHub Actions 的 Git 提交比對。

在同一個 shell 依序執行下列四個模式。`CAP` 必須是新位置，採集器會建立它。`version` 的命令文字中須包含完整映像摘要，不能只記下未展開的變數名。下例只把固定的 `IMG` 展開到命令文字；其餘位置由子程序讀取已匯出的變數，不從待驗資料載入命令。

```sh
CAP="$TW/evidence/raw"
if (
  test ! -e "$CAP" || exit 2
  export SCAN="$APP/scan.py" SOCKET DB
  IMG='ghcr.io/google/osv-scanner-action@sha256:126ac5c936e5bb0180f012faec3e6916e57fcf505dc333c6b5024fa9f7c19de9'
  capture_raw() {
    python3 -I "$TOOLS/capture_evidence.py" --tw-dir "$TW" --workspace "$B/repo" \
      --milestone raw --name "$1" --rung integration --cmd "$2"
  }
  capture_raw osv-version \
    'python3 -I "$SCAN" version --socket "$SOCKET" --image '"$IMG" || exit $?
  capture_raw osv-db-check \
    'python3 -I "$SCAN" db-check --db-root "$DB"' || exit $?
  if capture_raw osv-source \
    'python3 -I "$SCAN" source --socket "$SOCKET" --image '"$IMG"' --db-root "$DB" --input "$SNAPSHOT" --raw "$RAW"'
  then source_rc=0; else source_rc=$?; fi
  if capture_raw osv-nuget \
    'python3 -I "$SCAN" nuget --socket "$SOCKET" --image '"$IMG"' --db-root "$DB" --input "$DEPS" --raw "$RAW"'
  then nuget_rc=0; else nuget_rc=$?; fi
  printf 'osv-source=%s osv-nuget=%s\n' "$source_rc" "$nuget_rc"
  if [ "$source_rc" -ne 0 ]; then exit "$source_rc"; else exit "$nuget_rc"; fi
); then
  raw_rc=0
else
  raw_rc=$?
  printf '原始掃描失敗，退出碼 %s，請核對 %s\n' "$raw_rc" "$CAP" >&2
fi
```

`CAP` 留在父層。即使啟用了 `set -e`，`if ( … )` 也會讓父層接住子 shell 的退出碼 `raw_rc`，保留 `TRACE`、`APP`、`OUT` 等變數。子 shell 明確處理各步失敗，不依賴 `set -e`。四份採集紀錄分開保存，原始軌以各檔 `exit_code` 和 `raw_rc` 判定，不能拿 `printf` 或整個 `if` 的狀態代替。獨立 CI 掃描工作須以 `exit "$raw_rc"` 結束該工作，不要在互動父層執行這個退出命令。若第二軌另開 shell，請帶入同輪的 `B`、`SHA`、`SDK`、`DB`、`CAP`、`TRACE`、`SOCKET`、`API_ID`、`WORKER_ID` 和完整證據，依下段重設 `APP`、`OUT`，不要重跑初始化。`osv-source` 必須為 0；`osv-nuget` 為 1 時，必須先確認兩份原文及診斷訊息完整、確為命中而非工具異常，才能進入逐筆判定。`version` 或 `db-check` 的任何失敗都應立即停止。

採集器的 JSON 是執行紀錄，**不是**掃描器的 JSON。`scan.py` 的 `source` 與 `nuget` 會分別用 `osv-source`、`osv-nuget` 作檔名前綴，將原始 stdout、stderr 另存為 `raw/<名稱>.json`、`raw/<名稱>.stderr`，並原樣傳回輸出和退出碼。`raw/<名稱>.meta.json` 包含實際參數陣列 `argv`、整數 `exit_code` 以及 `json`、`stderr` 兩個物件，各含 `bytes` 和 `sha256`。不要合併串流、重排 JSON 或使用 `|| true`。保留採集器的同名紀錄與日誌，兩個目錄不可共用。

獨立稽核原始軌並永久保存原始輸出、日誌、命令、工具版本、資料庫摘要及稽核結果。若掃描逾時、資料庫不全、未解析套件、診斷異常，或退出碼與實際命中不符，停止判定。重試一律用新目錄，不能搬移或覆寫先前的失敗。

## 第二軌：重建索引並量測映像

在受信任的本機環境、同一證據根目錄執行。`collect.py` 會讀取索引所需的本機檔案，不會代替你還原、建置或掃描。`runtime.py` 需要本機 Docker Unix socket，僅可使用自己建置並核准的兩個映像。不要將 socket 暴露給掃描器、應用程式或不受信任的工具。

```sh
APP="$B/repo/.github/scripts/nuget_applicability"
OUT="$B/manifests"
python3 -I "$APP/collect.py" --repo "$B/repo" --snapshot "$B/src" \
  --deps "$B/deps" --raw "$B/raw" --captures "$CAP" \
  --sdk-root "$SDK" --db-root "$DB" --trace "$TRACE" \
  --configuration Debug --commit "$SHA" --output "$OUT/index.json"

python3 -I "$APP/runtime.py" --commit "$SHA" --socket "$SOCKET" \
  --api-id "$API_ID" --worker-id "$WORKER_ID" --output "$OUT/images.json"
```

`API_ID`、`WORKER_ID` 分別取自本輪以 `infra/dockerfiles/Dockerfile.api`、`infra/dockerfiles/Dockerfile.worker` 建置的本機映像 ID，格式為 `sha256:` 加 64 位小寫十六進位，不接受可移動的標籤。獨立核對建置提交、平台、映像 ID 和入口；`--commit` 本身不能證明建置來源。量測使用 `dotnet --list-runtimes`，不啟動產品。`images.json` 的 `commit` 與 `images.api`、`images.worker` 必須齊全；每個映像都要有 `id` 和 `frameworks`，記錄 `Microsoft.NETCore.App` 與 `Microsoft.AspNetCore.App` 的版本。

### 外部摘要與信任邊界

獨立驗收者必須在判定前完成以下核對；即使工具退出 0，也不能省略：

1. 以受保護的提交為準，逐一比對 `scan.py`、`collect.py`、`runtime.py`、`check.py` 和 `advisories.json` 的原始位元組與 SHA-256。執行副本、追蹤快照和索引中的對應紀錄必須一致。外部掃描器、資料庫和採集器另記來源及摘要。**舊版 M0 索引沒有同版完整工具與政策，只能作為特徵案例，不能放行。** 不可複製新版工具到舊提交或手補索引，必須以含完整工具的提交重新建置、掃描及採集。
2. 從同一提交的兩份獨立建置證據，分別核對 API 與 Worker 的 Dockerfile、建置內容、平台及完整映像 ID，逐一對照 `images.json`。`runtime.py` 的 `commit` 來自呼叫端參數，無法自行證明映像屬於該提交。缺少任何一份建置紀錄、使用舊映像或只有標籤，都必須阻塞。
3. 重算兩次掃描的解析數、排除數和每筆公告。每個專案須有唯一選定目標，`.deps.json` 的 `libraries` 與該目標下的鍵集合必須完整相等，包括沒有命中的項目。截斷或多出未映射項目均不可放行。確認逐筆判定都有依據及理由；若整體完整性未通過，不得引用局部的 `not_applicable` 結果。

完成核對後，將 `index.json`、`images.json` 的 SHA-256 和提交 SHA 另存於受保護的驗收紀錄。執行下列指令時，`INDEX_SHA256` 和 `IMAGES_SHA256` 應從該紀錄取得，不是當場雜湊待驗檔後原樣傳入。摘要能偵測釘選後的變動，不能證明原始證據可信。索引會指向主機上的實際檔案，僅接受本機可信來源；保留原目錄與權限，不上傳含路徑的原始資料。

```sh
python3 -I "$APP/check.py" --index "$OUT/index.json" --index-sha256 "$INDEX_SHA256" \
  --images "$OUT/images.json" --images-sha256 "$IMAGES_SHA256" \
  --commit "$SHA" --output "$OUT/decision.json"
```

在新的驗收軌中另存上述命令、輸出與退出碼，雙向記錄原始證據位置與摘要。不得事後修改原始檔來補連結。只有退出 0、`decision` 為 `pass`、`blockers` 為空、`findings` 逐筆核對，且回歸、機械稽核及獨立複核全部通過，才可記載「適用性驗收通過，原始掃描仍有命中」。任何非零、缺報告或 `blocked` 都不得放行。

## 判讀與維護

- **組件識別版不等於產品版。** 例如 `.deps.json` 中的 `10.0.0.0` 可能只是參考組件的識別版，不能直接推論實作是否修補。逐一核對來源、目標框架、`referenceassembly`、`compileOnly`、編譯項目、公告 ID 與別名。實際套件、同名套件衝突或新增命中都不能套用參考組件判定。
- **解析不等於載入。** 從整合測試主機追蹤的 `TRUSTED_PLATFORM_ASSEMBLIES` 比對唯一實作路徑、檔案摘要、`ProductVersion`、`FileVersion` 及所選共享框架，再核對兩個映像的框架是否達到各公告門檻。這不能證明 DLL 已被呼叫，也不能外推至正式環境。
- **浮動版本必須有著落。** 來源掃描排除的每筆浮動宣告都須能在該專案 `project.assets.json` 及實際 `.deps.json` 唯一對應。缺少目標、範圍不符、掃描輸入重複或數量不一致時，先核對還原與建置副本，不能刪除難以判定的項目。
- **公告表不是忽略清單。** 新增或消失的命中先阻塞。獨立核對官方安全公告與 .NET 發行資料、受影響產品線及第一個修補版後，才透過程式碼審查更新 `advisories.json` 的專案、目標、發行來源及摘要、逐筆 `library`、`framework`、`id`、`aliases`、`fixed`、`url`。新增應阻塞與可判定的回歸案例，從儲存庫根目錄執行 `python3 -I -m unittest discover -s tests/nuget_applicability`，再用新證據完整重跑兩軌。
- **常見錯誤。** `index_sha256`、`images_sha256` 或 `commit` 不符時，查驗獨立紀錄與提交，不改摘要遷就輸入。`raw_scan` 或 `integrity` 先比對原始位元組、日誌、掛載範圍與工具版本。`runtime` 或 `images` 先排除選錯測試主機、混用舊 SDK、映像入口或框架版本不一致；無法確認時維持阻塞。
