<!-- trunk-ignore-all(markdownlint/MD033) -->
<!-- trunk-ignore(markdownlint/MD041) -->
<div align="center">
  <img src=".github/resources/isotipo.png" height="180px" width="auto" alt="RomM Logo">

  <p><b>語言 / Language：</b> <a href="README.md">English</a> | <a href="README.zh-TW.md">繁體中文</a></p>

  <h3 style="font-size: 25px;">
    美觀、強大的自架復古遊戲 ROM 管理器與遊玩平台（<code>romm-CloudBtDw</code> 雲端 BT 擴充版）
  </h3>
</div>

<div align="center">
  <div dir="auto">
    <a href="https://trendshift.io/repositories/14133?utm_source=repository-badge&amp;utm_medium=badge&amp;utm_campaign=badge-repository-14133" target="_blank" rel="noopener noreferrer"><img src=".github/resources/trendshift-badge.svg" alt="Trendshift" width="250" height="58"/></a>
    <a href="https://news.ycombinator.com/item?id=44247964" target="_blank" rel="noopener noreferrer"><img src=".github/resources/hackernews-badge.svg" width="250px" alt="Hacker News 徽章"></a>
    <br />
    <a href="https://selfh.st/survey/2026-results/#favorite-software" target="_blank" rel="noopener noreferrer"><img src=".github/resources/selfhst-badge.svg" width="250px" alt="selfh.st 徽章"></a>
    <a href="https://discord.gg/invite/romm" target="_blank" rel="noopener noreferrer"><img src=".github/resources/discord-badge.svg" alt="Discord" width="250" height="58"/></a>
  </div>
</div>

---

# 🚀 `romm-CloudBtDw` 專屬擴充：雲端清單與 BT 按需下載模組

本分支（`yangyws/romm-CloudBtDw`）基於官方 [RomM (`rommapp/romm`)](https://github.com/rommapp/romm) 打造，完整保留原版所有功能，並額外提供**可插拔的雲端清單獨立模組 + Aria2 單檔按需 BT 下載**、**台灣繁體中文名稱對照**與 **外部掌機 App（如 [R-Shop-zh](https://github.com/yangyws/R-Shop)）遠端控制 API**：

- **Minerva 雲端清單整合 BT P2P 下載**：在各平台獨立「Minerva 雲端清單」頁籤匯入雲端目錄，並以 Aria2 進行單檔按需 BT P2P 下載（`seed-time=0` 下載完成即停種），支援任務總管暫停／繼續／取消與一鍵清除已完成紀錄。
- **預設停用，未啟用與原版一樣**：未設定雲端來源網址前，所有雲端清單與 BT 相關介面皆自動隱藏，使用體驗與原版 RomM 完全一致。
- **5 大來源封面補齊與每 6 小時全平台背景定期預載**：依序支援 **Libretro → LaunchBox → IGDB → SteamGridDB → ScreenScraper** 補抓封面，啟動後每 6 小時自動在背景巡檢全平台補齊缺漏封面。
- **「繁體中文對照」獨立頁籤（含定期背景補全）**：內建 `opencc`（`s2twp`）與台灣遊戲譯名修正表，支援逐一比對各平台 CSV SHA 異動與明細顯示，並每 6 小時於背景自動檢查來源與補全中文名稱。
- **免責與合規聲明**：本專案僅為通用開源管理工具與 Aria2 任務介面，**不內建、亦不提供任何第三方網站網址、種子檔案或受版權保護的 ROM**；請僅用於個人合法備份、開源／公有領域（Public Domain）與自製（Homebrew）遊戲內容，並僅限私人區網或 Tailscale 內網環境使用。

| 方法 | 端點 | 說明 |
| :--- | :--- | :--- |
| `POST` | `/api/minerva/download-rom/{rom_id}` | 依 `rom_id` 自動比對雲端索引並啟動 NAS Aria2 單檔 BT 下載，回傳任務 `gid` |
| `GET` | `/api/minerva/tasks` | 查詢目前 Aria2 BT 任務、下載進度、速度與狀態（可帶 `?platform_folder=` 篩選） |
| `POST` | `/api/minerva/tasks/{gid}/pause` | 暫停指定 `gid` 的 BT 下載任務 |
| `POST` | `/api/minerva/tasks/{gid}/resume` | 繼續指定 `gid` 的 BT 下載任務 |
| `DELETE` | `/api/minerva/tasks/{gid}` | 取消並移除指定 `gid` 的 BT 下載任務 |
| `DELETE` | `/api/minerva/tasks/clear-finished` | 依 `scope=completed\|error\|finished` 批次清除已入庫或失敗紀錄 |
| `GET` | `/api/minerva/rom-availability/{rom_id}` | 查詢指定 `rom_id` 是否具備雲端索引 |
| `POST` | `/api/minerva/library/sync-tw-names` | 依單一平台或全平台逐一檢查 CSV SHA 並同步台灣繁體中文名稱 |

### Docker 映像檔部署（GHCR）

```yaml
services:
  romm:
    image: ghcr.io/yangyws/romm-cloudbtdw:latest
    container_name: romm
    restart: unless-stopped
    environment:
      - DB_HOST=romm-db
      - DB_NAME=romm
      - DB_USER=romm-user
      - DB_PASSWD=your_password
      - ROMM_AUTH_SECRET_KEY=your_secret_key
      # 選用：若僅搭配掌機使用，可停用網頁 EmulatorJS 直接遊玩功能
      - DISABLE_EMULATOR_JS=true
    volumes:
      - romm_resources:/romm/resources
      - romm_redis_data:/redis-data
      - /path/to/your/library:/romm/library
      - /path/to/your/assets:/romm/assets
      - /path/to/your/config:/romm/config
    ports:
      - 8080:8080
```

---

# 總覽

在單一美觀且免費的自架應用程式中掃描、補齊中繼資料、瀏覽並遊玩你的 ROM 收藏。RomM 可從超過 10 個資料來源抓取遊戲資訊、跨裝置同步存檔，並支援超過 400 種主機與掌機平台，是模擬器玩家的必備工具。

<p align="center">
  <a href="https://demo.romm.app/" target="_blank" rel="noopener noreferrer"><img src=".github/resources/screenshots/preview.gif" alt="在 RomM 瀏覽遊戲庫並遊玩遊戲" width="1000" /></a>
</p>

## 核心特色

- 透過 [EmulatorJS][docs-emulatorjs] 與 [RuffleRS][docs-rufflers] 直接在瀏覽器中遊玩，免複雜設定
- 跨裝置同步[遊戲存檔與即時存檔][docs-saves]，並具備衝突解決機制
- 自動從 [IGDB][igdb-api]、[ScreenScraper][screenscraper-api]、[LaunchBox][launchbox-api] 與 [MobyGames][mobygames-api] 掃描並補齊中繼資料
- 從 [SteamGridDB][steamgriddb-api] 抓取自訂美術封面，並整合 [RetroAchievements][retroachievements-api] 追蹤遊戲成就
- 支援超過 [400 種平台][docs-supported-platforms]，完整管理多光碟遊戲、DLC、Mod、改版（Hacks）與說明書
- 內建 [ROM Patcher][docs-rom-patcher]，即時套用漢化補丁與改版檔案
- 透過細粒度[使用者權限管理][docs-users-and-roles]與 [OIDC 單一登入][docs-oidc] 分享遊戲庫
- 支援官方 [Playnite 外掛][playnite-app]、[Android 掌機前端 Argosy][argosy-launcher] 與[開源掌機系統用戶端 Grout][grout]
- 永久免費開源：採用 AGPL-3.0 授權、無追蹤、無付費功能，資料完全由你掌控

## 安裝方式

最快上手的方式是參閱官方文件的[快速開始指南][docs-quick-start-guide]。若設定過程中遇到問題，請查閱[疑難排解指南][docs-troubleshooting]。

如果你偏好直接使用託管服務而不想自己架設：

<div align="center">
  <table>
    <tr>
      <td align="center">
        <a href="https://www.hostg.xyz/aff_c?offer_id=815&amp;aff_id=243561&amp;url_id=6779" target="_blank" rel="noopener noreferrer"><img src=".github/resources/hostinger-badge.svg" alt="部署於 Hostinger" width="250" height="58" /></a>
        <br />起價 <b>\$6.49/月</b> · <a href="https://docs.romm.app/latest/install/hostinger/">設定指南</a>
      </td>
      <td align="center">
        <a href="https://corehost.io/p/romm" target="_blank" rel="noopener noreferrer"><img src=".github/resources/corehost-badge.svg" alt="部署於 CoreHost" width="250" height="58" /></a>
        <br />起價 <b>\$2.30/月</b> · <a href="https://docs.romm.app/latest/install/corehost/">設定指南</a>
      </td>
    </tr>
  </table>
</div>

<sub><i>Hostinger 與 CoreHost 負責上述託管安裝的部署與基礎設施支援；價格僅供參考，雙方皆會將部分收益回饋以資助 RomM 開源專案。</i></sub>

## 官方應用程式

### <a href="https://github.com/rommapp/playnite-plugin"><img src=".github/resources/screenshots/app-playnite.webp" width="420" align="left" alt="Playnite 遊戲庫" /></a><a href="https://github.com/rommapp/playnite-plugin"><img src=".github/resources/playnite-logo.svg" height="28" align="top" alt="Playnite logo" /></a> Playnite 外掛

輕鬆將你的復古遊戲收藏整合進 [Playnite](https://playnite.link/)，在 PC 上透過單一介面統一管理所有遊戲。

`Windows` `桌面端` `QR 配對`

<a href="https://github.com/rommapp/playnite-plugin?tab=readme-ov-file#installation"><img src=".github/resources/playnite-install-button.svg" width="134" height="38" align="middle" alt="安裝" /></a>&nbsp;&nbsp;<sub>作者 <a href="https://github.com/gantoine">@gantoine</a></sub>

<br clear="left" />

### <a href="https://github.com/rommapp/argosy-launcher"><img src=".github/resources/screenshots/app-argosy.webp" width="420" align="left" alt="Argosy 遊戲庫" /></a><a href="https://github.com/rommapp/argosy-launcher"><img src=".github/resources/argosy-logo.svg" height="28" align="top" alt="Argosy logo" /></a> Argosy

專為 Anbernic、Retroid Pocket、Odin 等掌機打造的手把優先介面，支援遊戲庫同步、按需下載遊戲與成就追蹤。

`Android` `掌機` `QR 配對` `存檔同步`

<a href="https://github.com/rommapp/argosy-launcher/releases/latest/"><img src=".github/resources/argosy-download-button.svg" width="134" height="38" align="middle" alt="下載" /></a>&nbsp;&nbsp;<sub>作者 <a href="https://github.com/tmgast">@tmgast</a></sub>

<br clear="left" />

### <a href="https://github.com/rommapp/grout"><img src=".github/resources/screenshots/app-grout.webp" width="420" align="left" alt="Grout 多選介面" /></a><a href="https://github.com/rommapp/grout"><img src=".github/resources/grout-logo.svg" height="28" align="top" alt="Grout logo" /></a> Grout

專為開源掌機客製系統*打造的輕量用戶端，可無線下載遊戲、封面與 BIOS 檔案，並在遊玩時自動同步存檔。

`Linux` `掌機` `存檔同步`

<a href="https://grout.romm.app/getting-started/"><img src=".github/resources/grout-quick-start-button.svg" width="134" height="38" align="middle" alt="快速開始" /></a>&nbsp;&nbsp;<sub>作者 <a href="https://github.com/BrandonKowalski">@BrandonKowalski</a></sub>

<sub><i>*支援 Allium、Batocera、Knulli、MinUI、muOS、NextUI、Onion、ROCKNIX、Spruce 與 TrimUI。</i></sub>

## 社群專案

以下是由社群成員維護的精彩周邊專案（請注意 RomM 團隊不會定期審查其原始碼）：

### 電視與行動裝置

- [Cannoli][cannoli]：內建 libretro 核心的 Android 復古遊戲前端，作者 [@CannoliHQ](https://github.com/CannoliHQ)
- [iiSU][iisu]：視覺優先的 Android 掌機啟動器（目前為 Alpha 階段），作者 [@iisu-network](https://github.com/iisu-network)
- [Manic EMU][manicemu]：介面流暢的全方位 iOS 模擬器，作者 [@Manic-EMU](https://github.com/Manic-EMU)
- [R-Shop][r-shop]（與支援本專案雲端 BT 的繁中共存版 [R-Shop-zh](https://github.com/yangyws/R-Shop)）：手把優先的 Android 掌機與電視遊戲管理器，作者 [@AverageConsumer](https://github.com/AverageConsumer)
- [romm-ios-app][romm-ios-app]：原生 iOS 用戶端，作者 [@ilyas-hallak](https://github.com/ilyas-hallak)
- [RomMMobile][rommmobile]：可將遊戲直接下載至既有前端資料夾的 Android 應用，作者 [@pippopapera](https://github.com/pippopapera)
- [RomMulus][rommulus]：內建模擬器核心與存檔同步的 Android TV 應用，作者 [@DEV-DUFORD](https://github.com/DEV-DUFORD)
- [ZNeko Launcher][zneko-launcher]：跨裝置管理、探索與遊玩的 Android 啟動器，作者 [@zneko-org](https://github.com/zneko-org)

### 桌面端

- [Freegosy][freegosy]：支援存檔同步的跨平台遊戲管理器，作者 [@abduznik1](https://gitlab.com/abduznik1)
- [LaunchBox RomM Plugin][launchbox-romm-plugin]：在 LaunchBox 匯入、安裝與移除 RomM 遊戲的外掛，作者 [@phscezario](https://github.com/phscezario)
- [NeoStation][neostation-frontend]：多平台模擬器前端，作者 [@misobadev](https://github.com/misobadev)
- [Omakade][omakade]：為 Omarchy 打造的本機優先遊戲庫，作者 [@btsouth](https://github.com/btsouth)
- [RetroBat][retrobat]：整合 EmulationStation、RetroArch 與獨立模擬器的 Windows 前端，作者 [@RetroBat-Official](https://github.com/RetroBat-Official)
- [RetroVault][retrovault]：原生 macOS 遊戲庫與播放器，作者 [@kennethreitz](https://github.com/kennethreitz)
- [romm-client][romm-client]：桌面端用戶端，作者 [@chaun14](https://github.com/chaun14)
- [RomMate][rommate]：瀏覽收藏的桌面應用程式，作者 [@brenoprata10](https://github.com/brenoprata10)
- [RomP][romp]：在獨立沙盒執行每款遊戲的 Windows / macOS / Linux 播放器，作者 [@RompEmu](https://github.com/RompEmu)
- [Vermouth][vermouth]：KDE 優先的原生 Linux 遊戲啟動器，作者 [@dekomote](https://github.com/dekomote)

### 掌機端

- [ChaOS][chaos]：支援著色器、PortMaster 與 RomM 的 TrimUI Brick 客製系統，作者 [@SkyWalker541](https://github.com/SkyWalker541)
- [decky-emudeck-romm][decky-emudeck-romm]：將 RomM 遊戲同步進 EmuDeck 的 Decky 外掛，作者 [@chenasraf](https://github.com/chenasraf)
- [Gameflow Deck][gameflow-deck]：手把優先的掌機前端，作者 [@simeonradivoev](https://github.com/simeonradivoev)
- [KONSORU][konsoru]：專為 AYN Thor 打造的主機主題首頁啟動器，作者 [@FabianZettl](https://github.com/FabianZettl)
- [romm3ds][romm3ds]：Nintendo 3DS 存檔同步管理器，作者 [@owenlejeune](https://github.com/owenlejeune)
- [RomMix][rommix]：適用 Linux 與 Steam Deck 的 Big Picture 風格前端，作者 [@leclercb](https://github.com/leclercb)
- [Tender][romm-tender]：Steam Deck 遊戲庫與存檔同步 Decky Loader 外掛，作者 [@danielcopper](https://github.com/danielcopper)
- [unifideck][unifideck]：整合 Steam、Epic、GOG 與其他遊戲庫的 Decky 外掛，作者 [@mubaraknumann](https://github.com/mubaraknumann)
- [Vita RomM][vita-romm]：PS Vita 自製瀏覽與下載用戶端，作者 [@denkacn](https://github.com/denkacn)

### 家用主機

- [cabinetos][cabinetos]：基於 Bazzite 的電視遊戲主機系統，用手把暢玩 RomM 伺服器上的全部遊戲，作者 [@MMagTech](https://github.com/MMagTech)
- [RommDeck][rommdeck]：支援遊戲下載、雙向存檔同步與模擬器設定檔的 Steam Deck 用戶端，作者 [@s0liton](https://github.com/s0liton)
- [RommPS][rommps]：支援遊戲下載與存檔同步的越獄 PS5 用戶端，作者 [@s0liton](https://github.com/s0liton)
- [SwitchRomM][switchromm]：Nintendo Switch 自製瀏覽與下載用戶端，作者 [@Shalasere](https://github.com/Shalasere)

### 同步工具

- [RetroArch Sync][romm-retroarch-sync]：將 RetroArch 遊戲庫與 RomM 同步，作者 [@Covin90](https://github.com/Covin90)
- [Syncthing sync][syncthing-sync]：將 Syncthing 遊戲庫推送至 RomM 的 Docker 服務，作者 [@amn-96](https://github.com/amn-96)

### 系統整合

- [GGRequestz][ggrequestz]：遊戲探索與許願工具，作者 [@XTREEMMAK](https://github.com/XTREEMMAK)
- [JellyEmu][jellyemu]：為 Jellyfin 加入遊戲支援的外掛，作者 [@Jellyfin-PG](https://github.com/Jellyfin-PG)
- [Moonfin Plugin][plugin]：連結 Moonfin 用戶端與 RomM 遊戲庫的伺服器外掛，作者 [@Moonfin-Client](https://github.com/Moonfin-Client)
- [romm-comm][romm-comm-discord-bot]：Discord 機器人，作者 [@idio-sync](https://github.com/idio-sync)
- [Wizarr][wizarr]：支援 Plex、Jellyfin、RomM 等媒體伺服器的自動使用者邀請工具，作者 [@wizarrrr](https://github.com/wizarrrr)

## 支持原專案

歡迎在 Open Collective 贊助支持 RomM 開發。資金用於主機、開發與維護，並會部分回饋給社群生態專案。

<div align="center">
  <div dir="auto">
    <a href="https://opencollective.com/romm" target="_blank" rel="noopener noreferrer"><img src=".github/resources/opencollective-badge.svg" alt="Open Collective" width="250" height="58"/></a>
  </div>
</div>

## 企業贊助

以下企業免費提供開發工具支持 RomM：

<div align="center">
  <div dir="auto">
    <a href="https://www.greptile.com/?utm_source=oss_badge&amp;utm_medium=readme&amp;utm_campaign=greptile_for_open_source" target="_blank" rel="noopener noreferrer"><img src=".github/resources/greptile-badge.svg" alt="Greptile" width="250" height="58"/></a>
    <a href="https://socket.dev/" target="_blank" rel="noopener noreferrer"><img src=".github/resources/socket-badge.svg" alt="Socket" width="250" height="58"/></a>
  </div>
</div>

## 友好專案

以下為推薦的相關開源專案：

- [Lutris](https://lutris.net/)：Linux 開源遊戲平台
- [Cocoon](https://cocoon-shell.com/)：手把優先的 Android 復古掌機前端
- [muOS](https://muos.dev/)：Anbernic 等掌機客製系統
- [RetroDECK](https://retrodeck.net/)：SteamOS 與 Linux 復古遊戲整合套件
- [Steam ROM Manager](https://steamgriddb.github.io/steam-rom-manager/)：將 ROM 匯入 Steam 的管理工具
- [Hasheous](https://hasheous.org/)：透過雜湊值比對遊戲中繼資料的服務
- [Gaseous](https://github.com/gaseous-project/gaseous-server)：另一款內建網頁模擬器的 ROM 管理器
- [Playmatch](https://github.com/RetroRealm/playmatch)：ROM 雜湊比對微服務
- [EmulatorJS](https://emulatorjs.org/)：可嵌入的瀏覽器模擬器
- [PortMaster](https://portmaster.games/)：Linux 掌機原生遊戲移植平台
- [MelonLoader](https://melonloader.co/)：通用 Unity 遊戲模組載入器
- [NextUI](https://nextui.loveretro.games/)：基於 MinUI 的 TrimUI 掌機客製系統
- [RetroAchievements](https://retroachievements.org/)：復古遊戲成就系統

## 免責聲明

> [!NOTE]
> RomM 是一款遊戲庫管理與播放工具，**不包含、不散布、也不提供任何 ROM、BIOS、韌體或解密金鑰**。
>
> - 請僅使用您有權使用的檔案（例如自行備份的檔案、自製遊戲或免費軟體），並遵守當地法律。
> - **本專案不鼓勵盜版。** 嚴禁在任何專案空間請求或提供受版權保護的內容連結。
> - 所有商標均屬於其各自擁有者，僅用於說明相容性。

<!-- docs links -->

[docs-quick-start-guide]: https://docs.romm.app/latest/Getting-Started/Quick-Start-Guide/
[docs-supported-platforms]: https://docs.romm.app/latest/Platforms-and-Players/Supported-Platforms/
[docs-emulatorjs]: https://docs.romm.app/latest/Platforms-and-Players/EmulatorJS-Player/
[docs-rufflers]: https://docs.romm.app/latest/Platforms-and-Players/RuffleRS-Player/
[docs-troubleshooting]: https://docs.romm.app/latest/Troubleshooting/Scanning-Issues/
[docs-saves]: https://docs.romm.app/latest/using/saves-and-states/
[docs-rom-patcher]: https://docs.romm.app/latest/using/rom-patcher/
[docs-users-and-roles]: https://docs.romm.app/latest/administration/users-and-roles/
[docs-oidc]: https://docs.romm.app/latest/administration/oidc/

<!-- External links -->

[igdb-api]: https://docs.romm.app/latest/Getting-Started/Metadata-Providers/#igdb
[screenscraper-api]: https://docs.romm.app/latest/Getting-Started/Metadata-Providers/#screenscraper
[mobygames-api]: https://docs.romm.app/latest/Getting-Started/Metadata-Providers/#mobygames
[launchbox-api]: https://docs.romm.app/latest/getting-started/metadata-providers/#launchbox
[steamgriddb-api]: https://docs.romm.app/latest/Getting-Started/Metadata-Providers/#steamgriddb
[retroachievements-api]: https://docs.romm.app/latest/Getting-Started/Metadata-Providers/#retroachievements
[romm-comm-discord-bot]: https://github.com/idio-sync/romm-comm
[romm-tender]: https://github.com/danielcopper/romm-tender
[playnite-app]: https://github.com/rommapp/playnite-plugin
[argosy-launcher]: https://github.com/rommapp/argosy-launcher
[ggrequestz]: https://github.com/XTREEMMAK/ggrequestz
[romm-client]: https://github.com/chaun14/romm-client
[romm-retroarch-sync]: https://github.com/Covin90/romm-retroarch-sync
[rommate]: https://github.com/brenoprata10/rommate
[freegosy]: https://gitlab.com/abduznik1/Freegosy
[rommulus]: https://github.com/DEV-DUFORD/rommulus
[retrovault]: https://github.com/kennethreitz/RetroVault
[gameflow-deck]: https://github.com/simeonradivoev/gameflow-deck
[rommix]: https://github.com/leclercb/rommix
[vita-romm]: https://github.com/denkacn/vita-romm
[r-shop]: https://github.com/AverageConsumer/R-Shop
[rommmobile]: https://github.com/pippopapera/RomMMobile
[konsoru]: https://github.com/FabianZettl/konsoru-launcher-releases
[grout]: https://github.com/rommapp/grout
[romm-ios-app]: https://github.com/ilyas-hallak/romm-ios-app
[romp]: https://github.com/RompEmu/RomP
[rommps]: https://github.com/s0liton/RommPS
[syncthing-sync]: https://github.com/amn-96/romm_syncthing_sync
[switchromm]: https://github.com/Shalasere/SwitchRomM
[omakade]: https://github.com/btsouth/omakade
[cannoli]: https://github.com/CannoliHQ/cannoli
[decky-emudeck-romm]: https://github.com/chenasraf/decky-emudeck-romm
[vermouth]: https://github.com/dekomote/vermouth
[iisu]: https://github.com/iisu-network/iiSU
[jellyemu]: https://github.com/Jellyfin-PG/JellyEmu
[manicemu]: https://github.com/Manic-EMU/ManicEMU
[neostation-frontend]: https://github.com/misobadev/neostation-frontend
[unifideck]: https://github.com/mubaraknumann/unifideck
[plugin]: https://github.com/Moonfin-Client/Plugin
[romm3ds]: https://github.com/owenlejeune/romm3ds
[launchbox-romm-plugin]: https://github.com/phscezario/launchbox-romm-plugin
[retrobat]: https://github.com/RetroBat-Official/retrobat
[chaos]: https://github.com/SkyWalker541/ChaOS
[wizarr]: https://github.com/wizarrrr/wizarr
[zneko-launcher]: https://github.com/zneko-org/zneko-launcher
[rommdeck]: https://github.com/s0liton/RommDeck
[cabinetos]: https://github.com/MMagTech/cabinetos
